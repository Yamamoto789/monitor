//! Read one regular ZIP32 member in memory. No paths are extracted to disk.
use super::Result;
use flate2::read::DeflateDecoder;
use std::io::Read;
const INVALID: &str = "Invalid public provider ZIP archive";
const MAX: usize = 32 * 1024 * 1024;
fn bytes(input: &[u8], offset: usize, size: usize) -> Result<&[u8]> {
    input
        .get(offset..)
        .and_then(|s| s.get(..size))
        .ok_or_else(|| INVALID.into())
}
fn short(input: &[u8], offset: usize) -> Result<usize> {
    Ok(u16::from_le_bytes(bytes(input, offset, 2)?.try_into().unwrap()) as usize)
}
fn long(input: &[u8], offset: usize) -> Result<usize> {
    Ok(u32::from_le_bytes(bytes(input, offset, 4)?.try_into().unwrap()) as usize)
}
pub(super) fn member(input: &[u8], sheet: bool) -> Result<Vec<u8>> {
    let end = input.len().checked_sub(22).ok_or(INVALID)?;
    let eocd = (end.saturating_sub(65535)..=end)
        .rev()
        .find(|&i| input[i..].starts_with(b"PK\x05\x06") && short(input, i + 20) == Ok(end - i))
        .ok_or(INVALID)?;
    if long(input, eocd + 4)? != 0 {
        return Err(INVALID.into());
    }
    let count = short(input, eocd + 10)?;
    let dir = bytes(
        &input[..eocd],
        long(input, eocd + 16)?,
        long(input, eocd + 12)?,
    )?;
    let mut offset = 0;
    for _ in 0..count {
        let entry = bytes(dir, offset, 46)?;
        if !entry.starts_with(b"PK\x01\x02") {
            return Err(INVALID.into());
        }
        let n = short(entry, 28)?;
        let name = bytes(dir, offset + 46, n)?;
        offset += 46 + n + short(entry, 30)? + short(entry, 32)?;
        let matches = if sheet {
            name == b"xl/worksheets/sheet1.xml"
        } else {
            name.last_chunk::<4>()
                .is_some_and(|x| x.eq_ignore_ascii_case(b".txt"))
        };
        if !matches {
            continue;
        }
        let size = long(entry, 24)?;
        let method = short(entry, 10)?;
        let start = long(entry, 42)?;
        let local = bytes(input, start, 30)?;
        if size > MAX
            || short(entry, 8)? & 1 != 0
            || !local.starts_with(b"PK\x03\x04")
            || short(local, 8)? != method
            || bytes(input, start + 30, short(local, 26)?)? != name
        {
            return Err(INVALID.into());
        }
        let raw = bytes(input, start + 30 + n + short(local, 28)?, long(entry, 20)?)?;
        let data = match method {
            0 if raw.len() == size => raw.to_vec(),
            8 => {
                let mut data = Vec::new();
                DeflateDecoder::new(raw)
                    .take(size as u64 + 1)
                    .read_to_end(&mut data)
                    .map_err(|_| INVALID)?;
                data
            }
            _ => return Err(INVALID.into()),
        };
        if data.len() != size || crc32fast::hash(&data) as usize != long(entry, 16)? {
            return Err(INVALID.into());
        }
        return Ok(data);
    }
    Err(if sheet {
        "FINRA 歷史工作簿缺少 sheet1.xml"
    } else {
        "CFTC 歷史壓縮檔缺少文字資料"
    }
    .into())
}
