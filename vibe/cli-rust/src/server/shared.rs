//! Reaching the app-server every session of one workspace shares (ADR 0023).

use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{bail, Context, Result};
use serde::Deserialize;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::{tcp::OwnedReadHalf, tcp::OwnedWriteHalf, TcpStream};
use tokio::process::Command;
use tokio::sync::{mpsc, watch};

use super::process::write_lines;
use super::{Client, Launch, Notification};

/// How long a client waits for the endpoint it started to register itself.
const SPAWN_WAIT: Duration = Duration::from_secs(20);
/// How often the registry is re-read while waiting for it.
const POLL: Duration = Duration::from_millis(50);
/// How long one connect attempt may take before the record counts as stale.
const CONNECT_WAIT: Duration = Duration::from_secs(2);
/// How long the endpoint may take to answer the first line.
const HANDSHAKE_WAIT: Duration = Duration::from_secs(5);

/// The environment of a backend that measures something: a replayed fixture,
/// or a diagnostic command line. Sharing is the default everywhere else,
/// including a wheel install whose `VIBE_APP_SERVER_BIN` names an installed
/// binary, but never here: a session that attached to another measurement's
/// endpoint would be measuring that endpoint's sessions too.
const MEASUREMENT_BACKEND: [&str; 3] = [
    "VIBE_APP_SERVER_CMD",
    "VIBE_REPLAY_BIN",
    "VIBE_REPLAY_FIXTURE",
];

/// A session's own connection to the workspace's shared endpoint.
pub struct Shared {
    pub client: Client,
    pub notifications: mpsc::Receiver<Notification>,
    pub crash: watch::Receiver<bool>,
}

/// What an endpoint leaves behind for the clients that follow it.
#[derive(Deserialize)]
struct Record {
    #[serde(rename = "processId")]
    _process_id: u32,
    port: u16,
    token: String,
}

#[derive(Deserialize)]
struct Reply {
    ok: bool,
}

/// Whether this run shares its workspace's endpoint.
pub fn enabled() -> bool {
    should_share(
        std::env::var("VIBE_SHARED_APP_SERVER").ok().as_deref(),
        MEASUREMENT_BACKEND
            .iter()
            .any(|name| std::env::var_os(name).is_some()),
    )
}

/// Decide whether a run shares from already-read env values: sharing is the
/// default, so only an explicit `VIBE_SHARED_APP_SERVER=0` opts a session out,
/// and a measurement backend never shares whatever the flag says. Split out as
/// a pure function so it can be tested without touching process env.
pub fn should_share(flag: Option<&str>, measurement_backend: bool) -> bool {
    if matches!(flag, Some("0" | "false" | "no")) {
        return false;
    }
    !measurement_backend
}

/// Connect to the workspace's endpoint, starting one when none is live.
pub async fn connect(launch: &Launch) -> Result<Shared> {
    let directory = registry_directory()?;
    let key = endpoint_key(launch);
    if let Some(shared) = try_connect(&directory, &key).await {
        return Ok(shared);
    }
    start(launch, &key)?;
    let deadline = crate::clock::real_now() + SPAWN_WAIT;
    while crate::clock::real_now() < deadline {
        if let Some(shared) = try_connect(&directory, &key).await {
            return Ok(shared);
        }
        crate::clock::sleep_real(POLL).await;
    }
    bail!(
        "no shared app-server for this workspace after {}s",
        SPAWN_WAIT.as_secs()
    )
}

/// The directory the endpoints of this Vibe home register in.
pub fn registry_directory() -> Result<PathBuf> {
    let home = crate::utils::paths::vibe_home()
        .context("no Vibe home to keep a shared app-server registration in")?;
    Ok(home.join("active").join("mux"))
}

/// The workspace and installation this endpoint serves. Sessions whose
/// directory or launch differ never share: config and plugins are resolved
/// once per process, from its own directory.
pub fn endpoint_key(launch: &Launch) -> String {
    let workspace = launch
        .cwd
        .as_deref()
        .map(Path::to_string_lossy)
        .unwrap_or_default();
    let mut hash = Fnv(0xcbf2_9ce4_8422_2325);
    for part in [workspace.as_ref(), launch.program.as_str()]
        .into_iter()
        .chain(launch.args.iter().map(String::as_str))
    {
        hash.write(part.as_bytes());
        hash.write(&[0]);
    }
    format!("{:016x}", hash.0)
}

/// FNV-1a: a stable key on every run and every build of the client.
struct Fnv(u64);

impl Fnv {
    fn write(&mut self, bytes: &[u8]) {
        for byte in bytes {
            self.0 ^= u64::from(*byte);
            self.0 = self.0.wrapping_mul(0x0000_0100_0000_01b3);
        }
    }
}

/// One attempt at a live endpoint: None when there is no record, or it names
/// a process that is gone.
async fn try_connect(directory: &Path, key: &str) -> Option<Shared> {
    let record = record(directory, key)?;
    let stream = tokio::time::timeout(
        CONNECT_WAIT,
        TcpStream::connect((Ipv4Addr::LOCALHOST, record.port)),
    )
    .await
    .ok()?
    .ok()?;
    let _ = stream.set_nodelay(true);
    let (read, write) = stream.into_split();
    match handshake(read, write, &record.token).await {
        Ok(shared) => Some(shared),
        Err(error) => {
            tracing::debug!(
                port = record.port,
                "the shared app-server did not answer: {error:#}"
            );
            None
        }
    }
}

fn record(directory: &Path, key: &str) -> Option<Record> {
    let bytes = std::fs::read(directory.join(format!("{key}.json"))).ok()?;
    serde_json::from_slice(&bytes).ok()
}

/// Prove this client may be served, then hand the framed stream to a `Client`.
async fn handshake(read: OwnedReadHalf, mut write: OwnedWriteHalf, token: &str) -> Result<Shared> {
    let line = serde_json::to_string(&serde_json::json!({ "token": token }))?;
    write.write_all(line.as_bytes()).await?;
    write.write_all(b"\n").await?;
    write.flush().await?;
    let mut reader = BufReader::new(read);
    let mut reply = String::new();
    tokio::time::timeout(HANDSHAKE_WAIT, reader.read_line(&mut reply))
        .await
        .context("the shared app-server never answered")??;
    let reply: Reply = serde_json::from_str(&reply).context("a malformed handshake reply")?;
    if !reply.ok {
        bail!("the shared app-server refused this client");
    }
    let (to_writer, frames) = mpsc::unbounded_channel();
    write_lines(write, frames);
    let (client, notifications, crash) = Client::wire(reader, to_writer);
    Ok(Shared {
        client,
        notifications,
        crash,
    })
}

/// Start the endpoint for `key`, detached: it outlives this client, and ends
/// when its last session does.
fn start(launch: &Launch, key: &str) -> Result<()> {
    let mut command = Command::new(&launch.program);
    command
        .args(&launch.args)
        .arg("--shared-endpoint")
        .arg(key)
        // Its own group, so no signal meant for this terminal reaches it, and
        // no descriptor of it: the endpoint logs to the Vibe home.
        .process_group(0)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
    if let Some(cwd) = &launch.cwd {
        command.current_dir(cwd);
    }
    for name in crate::credentials::dotenv::dotenv_set_keys() {
        command.env_remove(name);
    }
    crate::child_env::strip_tokio_command(&mut command);
    let mut child = command
        .spawn()
        .with_context(|| format!("start `{}` as a shared app-server", launch.program))?;
    tracing::info!(pid = child.id(), key, "Started a shared app-server");
    // Reaped while this client lives; reparented to init when it goes.
    crate::work::spawn_daemon(async move {
        let _ = child.wait().await;
    });
    Ok(())
}
