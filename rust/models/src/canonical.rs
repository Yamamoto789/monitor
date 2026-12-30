use serde_json::Value;

// Match Python's sorted keys, ASCII strings and two-digit signed exponents so
// Python can also recognize the latest Rust record without appending a revision.
pub fn canonical(value: &Value) -> String {
    use std::fmt::Write;
    fn push(out: &mut String, v: &Value) {
        match v {
            Value::Object(object) => {
                out.push('{');
                let mut keys: Vec<_> = object.keys().collect();
                keys.sort_unstable();
                for (i, key) in keys.into_iter().enumerate() {
                    if i > 0 {
                        out.push(',');
                    }
                    quoted(out, key);
                    out.push(':');
                    push(out, &object[key]);
                }
                out.push('}');
            }
            Value::Array(items) => {
                out.push('[');
                for (i, item) in items.iter().enumerate() {
                    if i > 0 {
                        out.push(',');
                    }
                    push(out, item);
                }
                out.push(']');
            }
            Value::Number(n) if n.is_f64() => {
                let text = format!("{:?}", n.as_f64().unwrap());
                if let Some((mantissa, exponent)) = text.split_once('e') {
                    write!(out, "{mantissa}e{:+03}", exponent.parse::<i32>().unwrap()).unwrap();
                } else {
                    out.push_str(&text);
                }
            }
            Value::String(s) => quoted(out, s),
            _ => write!(out, "{v}").unwrap(),
        }
    }
    fn quoted(out: &mut String, s: &str) {
        for c in serde_json::to_string(s).unwrap().encode_utf16() {
            if c < 127 {
                out.push(c as u8 as char);
            } else {
                write!(out, "\\u{c:04x}").unwrap();
            }
        }
    }
    let mut output = String::new();
    push(&mut output, value);
    output
}
