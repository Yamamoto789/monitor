//! A one-shot JSON filter. No file paths, environment secrets or network access.
use std::io::{self, BufReader, BufWriter, Write};
fn main() -> Result<(), String> {
    let request =
        serde_json::from_reader(BufReader::new(io::stdin().lock())).map_err(|e| e.to_string())?;
    let output = monitor_models::evaluate(request)?;
    let mut writer = BufWriter::new(io::stdout().lock());
    serde_json::to_writer(&mut writer, &output).map_err(|e| e.to_string())?;
    writer
        .write_all(b"\n")
        .and_then(|_| writer.flush())
        .map_err(|e| e.to_string())
}
