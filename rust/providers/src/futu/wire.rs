//! OpenD JSON-over-TCP framing, as specified in the Futu OpenAPI protocol introduction.
//! Only InitConnect, Qot_GetOptionChain and Qot_GetSecuritySnapshot are supported.
use super::{Result, Value, json};
use std::{
    io::{Read, Write},
    net::{TcpStream, ToSocketAddrs},
    process::{Command, Stdio},
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant},
};

pub(super) const INIT: u32 = 1001;
pub(super) const CHAIN: u32 = 3209;
pub(super) const SNAPSHOT: u32 = 3203;
static CONNECTION_ID: AtomicU64 = AtomicU64::new(1);
const FRAME_LIMIT: usize = 12 * 1024 * 1024;
const IO_ERROR: &str = "Futu OpenD quote connection unavailable";

fn checksum(bytes: &[u8]) -> Result<[u8; 20]> {
    let mut child = Command::new("openssl")
        .args(["dgst", "-sha1", "-binary"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| "OpenD packet checksums require openssl")?;
    let write = child.stdin.take().expect("piped stdin").write_all(bytes);
    let out = child
        .wait_with_output()
        .map_err(|_| "OpenD packet checksum failed")?;
    if write.is_err() || !out.status.success() {
        return Err("OpenD packet checksum failed".into());
    }
    out.stdout
        .try_into()
        .map_err(|_| "Invalid OpenD packet checksum".into())
}

fn encode_header(protocol: u32, serial: u32, bytes: &[u8]) -> Result<[u8; 44]> {
    let mut header = [0u8; 44];
    header[..2].copy_from_slice(b"FT");
    header[2..6].copy_from_slice(&protocol.to_le_bytes());
    header[6] = 1;
    header[8..12].copy_from_slice(&serial.to_le_bytes());
    header[12..16].copy_from_slice(&(bytes.len() as u32).to_le_bytes());
    header[16..36].copy_from_slice(&checksum(bytes)?);
    Ok(header)
}

fn body_length(header: &[u8; 44], protocol: u32, serial: u32, remaining: usize) -> Result<usize> {
    if &header[..2] != b"FT"
        || header[2..6] != protocol.to_le_bytes()
        || header[6..8] != [1, 0]
        || header[8..12] != serial.to_le_bytes()
    {
        return Err("Unexpected OpenD quote response".into());
    }
    let size = u32::from_le_bytes(header[12..16].try_into().unwrap()) as usize;
    if size > FRAME_LIMIT || size > remaining {
        return Err("OpenD quote response too large".into());
    }
    Ok(size)
}

pub(super) struct Client {
    stream: TcpStream,
    serial: u32,
    deadline: Instant,
    remaining: usize,
}

impl Client {
    pub(super) fn connect() -> Result<Self> {
        let host = std::env::var("FUTU_OPEND_HOST").unwrap_or_else(|_| "127.0.0.1".into());
        let port = std::env::var("FUTU_OPEND_PORT")
            .unwrap_or_else(|_| "11111".into())
            .parse::<u16>()
            .map_err(|_| "Invalid FUTU_OPEND_PORT")?;
        let mut addrs = (host.as_str(), port)
            .to_socket_addrs()
            .map_err(|_| IO_ERROR)?;
        let stream = addrs
            .find_map(|addr| TcpStream::connect_timeout(&addr, Duration::from_secs(3)).ok())
            .ok_or(IO_ERROR)?;
        let mut client = Self {
            stream,
            serial: 0,
            deadline: Instant::now() + Duration::from_secs(45),
            remaining: 48 * 1024 * 1024,
        };
        client.call(
            INIT,
            json!({"clientVer":1,"clientID":format!("macro-monitor-{}-{}", std::process::id(), CONNECTION_ID.fetch_add(1,Ordering::Relaxed)),
                                 "recvNotify":false,"pushProtoFmt":1}),
        )?;
        Ok(client)
    }

    fn timeout(&self) -> Result<Duration> {
        self.deadline
            .checked_duration_since(Instant::now())
            .filter(|d| !d.is_zero())
            .map(|d| d.min(Duration::from_secs(10)))
            .ok_or_else(|| "OpenD quote request timed out".into())
    }

    fn read(&mut self, mut dst: &mut [u8]) -> Result<()> {
        while !dst.is_empty() {
            self.stream
                .set_read_timeout(Some(self.timeout()?))
                .map_err(|_| IO_ERROR)?;
            let n = self.stream.read(dst).map_err(|_| IO_ERROR)?;
            if n == 0 {
                return Err(IO_ERROR.into());
            }
            dst = &mut dst[n..];
        }
        Ok(())
    }

    pub(super) fn call(&mut self, protocol: u32, params: Value) -> Result<Value> {
        if !matches!(protocol, INIT | CHAIN | SNAPSHOT) {
            return Err("Invalid OpenD quote protocol".into());
        }
        self.serial += 1;
        let bytes =
            serde_json::to_vec(&json!({"c2s":params})).map_err(|_| "Invalid OpenD request")?;
        let mut header = encode_header(protocol, self.serial, &bytes)?;
        self.stream
            .set_write_timeout(Some(self.timeout()?))
            .map_err(|_| IO_ERROR)?;
        self.stream
            .write_all(&header)
            .and_then(|_| self.stream.write_all(&bytes))
            .map_err(|_| IO_ERROR)?;
        self.read(&mut header)?;
        let size = body_length(&header, protocol, self.serial, self.remaining)?;
        self.remaining -= size;
        let mut body = vec![0; size];
        self.read(&mut body)?;
        if header[16..36] != checksum(&body)? {
            return Err("Invalid OpenD response checksum".into());
        }
        let mut data: Value =
            serde_json::from_slice(&body).map_err(|_| "Invalid OpenD quote response")?;
        if data["retType"] != 0 {
            return Err(format!(
                "Futu OpenD quote protocol {protocol} failed (code {})",
                data["errCode"].as_i64().unwrap_or(-1)
            ));
        }
        Ok(data["s2c"].take())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn json_header_matches_documented_wire_layout() {
        // SHA-1("abc") is the standard published digest test vector.
        let header = encode_header(CHAIN, 0x01020304, b"abc").unwrap();
        assert_eq!(
            &header[..16],
            &[b'F', b'T', 0x89, 0x0c, 0, 0, 1, 0, 4, 3, 2, 1, 3, 0, 0, 0]
        );
        assert_eq!(
            &header[16..36],
            &[
                0xa9, 0x99, 0x3e, 0x36, 0x47, 0x06, 0x81, 0x6a, 0xba, 0x3e, 0x25, 0x71, 0x78, 0x50,
                0xc2, 0x6c, 0x9c, 0xd0, 0xd8, 0x9d
            ]
        );
        assert_eq!(header[36..], [0; 8]);
        assert_eq!(body_length(&header, CHAIN, 0x01020304, 3).unwrap(), 3);
        assert!(body_length(&header, CHAIN, 0x01020304, 2).is_err());
        assert!(body_length(&header, SNAPSHOT, 0x01020304, 3).is_err());
        assert!(body_length(&header, CHAIN, 2, 3).is_err());
    }
}
