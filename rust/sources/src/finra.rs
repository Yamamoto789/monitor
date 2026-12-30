//! Extract only the four published margin columns from the first worksheet/table.
use super::*;
use chrono::NaiveDate;

fn row(month: &str, [debit, cash, margin]: [f64; 3]) -> V {
    json!({
        "as_of": month,
        "debit_balance_usd": debit*1e6,
        "cash_free_credit_usd": cash*1e6,
        "margin_free_credit_usd": margin*1e6
    })
}

// Tokenize just the required element names and text. No external entities, scripts,
// shared-string lookups or formulas are evaluated. Excel's cached <v> is accepted.
fn tags(mut text: &str, mut visit: impl FnMut(&str, &str, &str)) {
    while let Some((_, after)) = text.split_once('<') {
        if let Some(comment) = after.strip_prefix("!--") {
            let Some((_, rest)) = comment.split_once("-->") else {
                break;
            };
            text = rest;
            continue;
        }
        let mut quote = None;
        let Some(end) = after.find(|c| match (quote, c) {
            (None, '>') => true,
            (None, '\'' | '"') => {
                quote = Some(c);
                false
            }
            (Some(q), x) if q == x => {
                quote = None;
                false
            }
            _ => false,
        }) else {
            break;
        };
        text = &after[end + 1..];
        let tag = after[..end].trim().trim_end_matches('/');
        let (name, attributes) = tag.split_once(char::is_whitespace).unwrap_or((tag, ""));
        let local = name.rsplit(':').next().unwrap_or_default();
        let name = if name.starts_with('/') && !local.starts_with('/') {
            format!("/{local}")
        } else {
            local.to_ascii_lowercase()
        };
        if matches!(name.as_str(), "script" | "style") {
            let end_tag = format!("</{name}>");
            let Some(close) = text
                .as_bytes()
                .windows(end_tag.len())
                .position(|v| v.eq_ignore_ascii_case(end_tag.as_bytes()))
            else {
                break;
            };
            text = &text[close + end_tag.len()..];
            continue;
        }
        visit(
            &name,
            attributes,
            text.split('<').next().unwrap_or_default(),
        );
    }
}
fn column(attrs: &str) -> Option<usize> {
    let cell = attrs
        .split_ascii_whitespace()
        .find_map(|v| v.strip_prefix("r="))?
        .trim_matches(['\'', '"']);
    let (c, n) = cell.split_at_checked(1)?;
    if !n.bytes().all(|x| x.is_ascii_digit()) {
        return None;
    }
    ["A", "B", "C", "D"].iter().position(|&v| v == c)
}
pub(super) fn workbook(raw: &[u8]) -> Result<Vec<V>> {
    let text = std::str::from_utf8(raw).map_err(|_| "Invalid FINRA worksheet encoding")?;
    let mut cells: [String; 4] = Default::default();
    let mut index = None;
    let mut rows = vec![];
    tags(text, |tag, attrs, value| match tag {
        "row" => cells = Default::default(),
        "c" => index = column(attrs),
        "/c" => index = None,
        "t" | "v" => {
            if let Some(i) = index {
                cells[i] = value.trim().to_string()
            }
        }
        "/row" => {
            if cells[0].len() != 7
                || NaiveDate::parse_from_str(&format!("{}-01", cells[0]), "%Y-%m-%d").is_err()
            {
                return;
            }
            let [Some(b), Some(c), Some(d)] = [1, 2, 3].map(|i| {
                cells[i]
                    .parse::<f64>()
                    .ok()
                    .filter(|x| (x * 1e6).is_finite())
            }) else {
                return;
            };
            rows.push(row(&cells[0], [b, c, d]));
        }
        _ => (),
    });
    if rows.is_empty() {
        return Err("FINRA 歷史工作簿沒有可解析資料".into());
    }
    rows.sort_by(|a, b| s(&a["as_of"]).cmp(s(&b["as_of"])));
    Ok(rows)
}
fn month(raw: &str) -> Option<String> {
    let b = raw.as_bytes();
    if b.len() != 6
        || !b[0].is_ascii_uppercase()
        || !b[1].is_ascii_lowercase()
        || !b[2].is_ascii_lowercase()
        || b[3] != b'-'
    {
        return None;
    }
    let month = [
        "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    ]
    .iter()
    .position(|&x| x == &raw[..3])?
        + 1;
    if !b[4..].iter().all(u8::is_ascii_digit) {
        return None;
    }
    let year = raw[4..].parse::<u16>().ok()?;
    Some(format!(
        "{}-{month:02}",
        year + if year < 69 { 2000 } else { 1900 }
    ))
}
fn amount(text: &str) -> Result<f64> {
    let raw: String = text
        .chars()
        .filter(|c| c.is_ascii_digit() || matches!(c, '.' | '-'))
        .collect();
    raw.parse::<f64>()
        .ok()
        .filter(|x| (x * 1e6).is_finite())
        .ok_or_else(|| format!("FINRA 金額無法解析: {text}"))
}
// Numeric character references must be decoded before stripping currency
// punctuation. Otherwise an encoded comma (&#44;) would add two digits.
fn append_text(out: &mut String, text: &str) {
    let mut parts = text.split('&');
    out.push_str(parts.next().unwrap_or_default());
    for part in parts {
        let Some((entity, tail)) = part.split_once(';') else {
            out.push('&');
            out.push_str(part);
            continue;
        };
        let decoded = if let Some(number) = entity
            .strip_prefix("#x")
            .or_else(|| entity.strip_prefix("#X"))
        {
            u32::from_str_radix(number, 16)
                .ok()
                .and_then(char::from_u32)
        } else if let Some(number) = entity.strip_prefix('#') {
            number.parse::<u32>().ok().and_then(char::from_u32)
        } else {
            match entity {
                "nbsp" => Some(' '),
                "comma" => Some(','),
                "period" => Some('.'),
                "dollar" => Some('$'),
                "amp" => Some('&'),
                _ => None,
            }
        };
        if let Some(value) = decoded {
            out.push(value);
            out.push_str(tail)
        } else {
            out.push('&');
            out.push_str(part)
        }
    }
}
pub(super) fn html(text: &str) -> Result<Vec<V>> {
    let mut cell = None;
    let mut cells: Vec<String> = vec![];
    let mut rows = vec![];
    tags(text, |tag, _, value| {
        match tag {
            "th" | "td" => cell = Some(String::new()),
            "/td" | "/th" => {
                if let Some(v) = cell.take() {
                    cells.push(v.trim().to_string())
                }
            }
            "/tr" => {
                if cells.len() >= 4
                    && let Some(day) = month(&cells[0])
                {
                    rows.push((
                        day,
                        [amount(&cells[1]), amount(&cells[2]), amount(&cells[3])],
                    ))
                }
                cells.clear()
            }
            _ => (),
        }
        if let Some(buf) = &mut cell {
            append_text(buf, value);
        }
    });
    if rows.is_empty() {
        return Err("FINRA margin 頁面沒有找到可解析的月度資料列".into());
    }
    rows.sort_by(|a, b| b.0.cmp(&a.0));
    rows.into_iter()
        .map(|(day, [b, c, d])| Ok(row(&day, [b?, c?, d?])))
        .collect()
}
