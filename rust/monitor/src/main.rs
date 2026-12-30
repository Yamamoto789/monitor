//! Macro Monitor's loopback service. All public paths are explicitly registered.
mod api;
mod backtests;
mod cache;
mod catalog;
mod commands;
mod cross_check;
mod daily;
mod disk;
mod enrichment;
mod episodes;
mod market_history;
mod options;
mod pages;
mod replay;
mod strategy;

use anyhow::{Context, Result, bail};
use axum::{
    Json, Router,
    body::{Body, to_bytes},
    extract::{ConnectInfo, Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, header},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    net::{IpAddr, SocketAddr},
    path::{Path, PathBuf},
    sync::Arc,
    time::Duration,
};
use tokio::{fs, net::TcpListener, time::timeout};

type Query = HashMap<String, String>;
type Shared = Arc<App>;
struct App {
    root: PathBuf,
    port: u16,
    ttls: Value,
    cache: cache::Cache,
    tasks: Arc<tokio::sync::Semaphore>,
}
const MAX_CSV: usize = 12 * 1024 * 1024;

fn error(status: u16, message: &str) -> Response {
    (
        StatusCode::from_u16(status).unwrap(),
        Json(json!({"error":message})),
    )
        .into_response()
}
fn tagged(mut res: Response, engine: &'static str) -> Response {
    res.headers_mut()
        .insert("x-monitor-engine", HeaderValue::from_static(engine));
    res
}
fn binary(data: Vec<u8>, mime: &str, filename: Option<&str>) -> Response {
    let Ok(content_type) = HeaderValue::from_str(mime) else {
        return error(502, "invalid response type");
    };
    let mut res = Body::from(data).into_response();
    res.headers_mut().insert(header::CONTENT_TYPE, content_type);
    if let Some(file) = filename {
        if file.contains(['"', '/', '\\']) {
            return error(502, "invalid filename");
        }
        let Ok(header) = HeaderValue::from_str(&format!("attachment; filename=\"{file}\"")) else {
            return error(502, "invalid filename");
        };
        res.headers_mut()
            .insert(header::CONTENT_DISPOSITION, header);
    }
    res
}
fn query(raw: Option<&str>) -> Query {
    let mut q = Query::new();
    for (k, v) in url::form_urlencoded::parse(raw.unwrap_or_default().as_bytes()) {
        if !v.is_empty() {
            q.entry(k.into_owned()).or_insert_with(|| v.into_owned());
        }
    }
    q
}
fn asset(path: &str) -> Option<&'static str> {
    if matches!(path, "/" | "/monitor" | "/leverage") {
        return Some("viz/monitor.html");
    }
    catalog::ASSETS
        .iter()
        .chain(catalog::LAB_ASSETS)
        .find(|a| a.0 == path)
        .map(|a| a.1)
}
async fn serve_asset(root: &Path, name: &str) -> Response {
    let file = root.join(name);
    let missing = || error(404, "dashboard asset 尚未安裝");
    // Do not expose a replacement file or directory through a symlink.
    if !fs::symlink_metadata(&file).await.is_ok_and(|m| m.is_file())
        || !fs::symlink_metadata(file.parent().unwrap())
            .await
            .is_ok_and(|m| m.is_dir())
    {
        return missing();
    }
    let mime = match file.extension().and_then(|x| x.to_str()) {
        Some("html") => "text/html; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("svg") => "image/svg+xml",
        Some("wasm") => "application/wasm",
        Some("json") => "application/json",
        Some("zip") => "application/zip",
        Some("js") => "application/javascript; charset=utf-8",
        _ => return missing(),
    };
    match fs::read(file).await {
        Ok(data) => binary(data, mime, None),
        Err(_) => missing(),
    }
}
fn same_origin(peer: IpAddr, port: u16, h: &HeaderMap) -> bool {
    let Some(host) = h.get("host").and_then(|s| s.to_str().ok()) else {
        return false;
    };
    peer == std::net::Ipv4Addr::LOCALHOST
        && h.get_all("host").iter().count() == 1
        && h.get_all("origin").iter().count() == 1
        && (host == format!("127.0.0.1:{port}") || host == format!("localhost:{port}"))
        && h.get("origin")
            .is_some_and(|v| *v == format!("http://{host}"))
}
async fn post(app: Shared, peer: IpAddr, r: Request) -> Response {
    let path = r.uri().path();
    if !matches!(path, "/api/options/spx-test" | "/api/options/spx-csv")
        || r.uri().query().is_some()
    {
        return error(404, "unknown path");
    }
    let h = r.headers();
    if !same_origin(peer, app.port, h) {
        return error(403, "local same-origin requests only");
    }
    let size = h.get(header::CONTENT_LENGTH).and_then(|x| x.to_str().ok());
    if path == "/api/options/spx-test" {
        if h.get("x-monitor-test").is_none_or(|x| x != "SPX")
            || h.contains_key(header::TRANSFER_ENCODING)
            || size.unwrap_or("0") != "0"
        {
            return error(400, "invalid SPX test request");
        }
        return api::quotes(app).await;
    }
    if h.contains_key(header::TRANSFER_ENCODING)
        || !h
            .get(header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .is_some_and(|v| {
                v.split(';')
                    .next()
                    .unwrap()
                    .trim()
                    .eq_ignore_ascii_case("text/csv")
            })
    {
        return error(415, "expected text/csv");
    }
    let Some(n) = size
        .filter(|s| s.len() <= 8 && s.bytes().all(|c| c.is_ascii_digit()))
        .and_then(|s| s.parse::<usize>().ok())
        .filter(|x| (1..=MAX_CSV).contains(x))
    else {
        return error(413, "請選擇非空、12 MiB 以內的 CSV。");
    };
    let dealer = h
        .get("x-dealer-model")
        .and_then(|v| v.to_str().ok())
        .map(str::to_owned);
    let Ok(Ok(body)) = timeout(Duration::from_secs(15), to_bytes(r.into_body(), MAX_CSV)).await
    else {
        return error(400, "Incomplete file");
    };
    if n != body.len() {
        return error(400, "Incomplete file");
    }
    api::csv(app, body.to_vec(), dealer).await
}
async fn get(app: Shared, path: &str, mut q: Query) -> Response {
    if q.get("symbol")
        .is_some_and(|s| s.contains(['/', '\\', '\0']) || matches!(s.as_str(), "." | ".."))
    {
        return error(400, "invalid symbol");
    }
    if path == "/health" {
        return Json(
            json!({"status":"ok","app":"monitor","engine":"rust","cached_keys":app.cache.len(),
            "compatibility_enabled":false,"api_routes":catalog::ENDPOINTS.len()}),
        )
        .into_response();
    }
    if let Some(name) = asset(path) {
        return serve_asset(&app.root, name).await;
    }
    if let Some(channel) = path.strip_prefix("/api/market-structure/channel/") {
        if channel.is_empty() || channel.contains('/') {
            return error(400, "missing channel_id");
        }
        q.insert("channel_id".into(), channel.to_owned());
    } else if let Some((_, symbol)) = catalog::ENDPOINTS.iter().find(|x| x.0 == path) {
        if *symbol && !q.contains_key("symbol") {
            return error(400, "缺少必要參數 symbol");
        }
    } else {
        let available: Vec<_> = std::iter::once("/health")
            .chain(catalog::ENDPOINTS.iter().map(|p| p.0))
            .collect();
        return (
            StatusCode::NOT_FOUND,
            Json(json!({"error":format!("未知路徑: {path}"),"available":available})),
        )
            .into_response();
    }
    api::dispatch(app, path, q).await
}
async fn dispatch(
    State(app): State<Shared>,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    r: Request,
) -> Response {
    let private = matches!(
        r.uri().path(),
        "/spx-test" | "/api/options/spx-test" | "/api/options/spx-csv"
    );
    let mut res = match *r.method() {
        Method::GET => get(app, r.uri().path(), query(r.uri().query())).await,
        Method::POST => post(app, peer.ip(), r).await,
        _ => error(405, "unsupported method"),
    };
    if !res.headers().contains_key("x-monitor-engine") {
        res = tagged(res, "rust")
    }
    if private {
        res.headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
        res.headers_mut()
            .insert(header::X_FRAME_OPTIONS, HeaderValue::from_static("DENY"));
    }
    res
}
fn read_json(path: &Path) -> Result<Value> {
    Ok(serde_json::from_reader(std::io::BufReader::new(
        std::fs::File::open(path)?,
    ))?)
}
fn root_dir() -> Result<PathBuf> {
    let cwd = std::env::current_dir()?;
    let root = if let Some(root) = std::env::var_os("MONITOR_ROOT") {
        PathBuf::from(root)
    } else if cwd.join("config/server_params.json").is_file() {
        cwd
    } else {
        std::env::current_exe()?
            .ancestors()
            .find(|p| p.join("config/server_params.json").is_file())
            .context("set MONITOR_ROOT to project directory")?
            .to_owned()
    };
    root.canonicalize().context("invalid project root")
}
#[tokio::main]
async fn main() -> Result<()> {
    let root = root_dir()?;
    let params = read_json(&root.join("config/server_params.json"))?;
    let mut host = params["host"].as_str().unwrap_or("127.0.0.1").to_owned();
    let mut port = u16::try_from(params["port"].as_u64().unwrap_or(8788))?;
    let mut args = std::env::args().skip(1).peekable();
    while let Some(flag) = args.next() {
        match flag.as_str() {
            "serve" => {}
            "--host" => host = args.next().context("missing host")?,
            "--port" => port = args.next().context("missing port")?.parse()?,
            "--native-only" => {} // retained for existing launch commands
            "pages" => return pages::run(&root, args.collect()),
            "port" => {
                println!("{port}");
                return Ok(());
            }
            "check-market" => return pages::check_market(&root),
            "backtest" | "combine" | "pit" | "records" | "export" | "snapshot" | "analyze"
            | "decay" => {
                return options::cli(&root, &flag);
            }
            "routes" => {
                println!("{}", serde_json::to_string(&catalog::ENDPOINTS)?);
                return Ok(());
            }
            "--help" | "-h" => {
                println!(
                    "macro-monitor [serve] [--host 127.0.0.1] [--port 8788] [--native-only]\nmacro-monitor routes | port | analyze | decay | snapshot | backtest | combine | pit | records | export | check-market\nmacro-monitor pages --help"
                );
                return Ok(());
            }
            _ => bail!("unknown argument {flag}"),
        }
    }
    if host == "localhost" {
        host = "127.0.0.1".into()
    }
    let addr = SocketAddr::new(host.parse()?, port);
    let listener = TcpListener::bind(addr).await?;
    let actual = listener.local_addr()?;
    let app = Arc::new(App {
        root,
        port: actual.port(),
        ttls: params["cache_ttl_seconds"].clone(),
        cache: cache::Cache::default(),
        tasks: Arc::new(tokio::sync::Semaphore::new(12)),
    });
    eprintln!("Monitor http://{actual}/monitor");
    axum::serve(
        listener,
        Router::new()
            .fallback(dispatch)
            .with_state(app)
            .into_make_service_with_connect_info::<SocketAddr>(),
    )
    .with_graceful_shutdown(async {
        let _ = tokio::signal::ctrl_c().await;
    })
    .await?;
    Ok(())
}
