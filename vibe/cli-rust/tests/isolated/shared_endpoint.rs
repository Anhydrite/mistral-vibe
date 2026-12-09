//! A session reaching its workspace's shared app-server: one connection each.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::tcp::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::TcpListener;
use tokio::sync::Mutex;

use vibe_rs::server::shared::{connect, endpoint_key, registry_directory};
use vibe_rs::server::{Launch, Notification};

const TOKEN: &str = "0123456789abcdef";

fn launch_in(cwd: &Path) -> Launch {
    Launch {
        program: "vibe-app-server".into(),
        args: vec!["--cli-plugins".into()],
        cwd: Some(cwd.to_path_buf()),
    }
}

/// A Vibe home of this test's own, so nothing it writes is the user's.
fn isolate_home() -> PathBuf {
    let home = std::env::temp_dir().join(format!(
        "vibe-shared-endpoint-test-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    let _ = std::fs::remove_dir_all(&home);
    std::fs::create_dir_all(&home).unwrap();
    std::env::set_var("VIBE_HOME", &home);
    home
}

fn register(launch: &Launch, port: u16) {
    let key = endpoint_key(launch);
    let directory = registry_directory().unwrap();
    std::fs::create_dir_all(&directory).unwrap();
    let record = json!({
        "processId": std::process::id(),
        "port": port,
        "token": TOKEN,
        "workspace": "/workspace",
        "version": "test",
    });
    std::fs::write(directory.join(format!("{key}.json")), record.to_string()).unwrap();
}

/// Two app-servers' worth of identity, so cross-talk would be visible.
struct Endpoint {
    port: u16,
    served: Arc<Mutex<Vec<u64>>>,
}

/// Answer `test/ping` with the connection's own id, and `test/note` with a
/// notification on that connection only.
async fn serve(read: OwnedReadHalf, mut write: OwnedWriteHalf, id: u64) {
    let mut reader = BufReader::new(read);
    let mut line = String::new();
    reader.read_line(&mut line).await.unwrap();
    let handshake: Value = serde_json::from_str(&line).unwrap();
    let ok = handshake["token"] == TOKEN;
    let reply = json!({"ok": ok, "processId": 1, "version": "test"});
    write
        .write_all(format!("{reply}\n").as_bytes())
        .await
        .unwrap();
    if !ok {
        return;
    }
    loop {
        line.clear();
        if reader.read_line(&mut line).await.unwrap() == 0 {
            return;
        }
        let frame: Value = serde_json::from_str(&line).unwrap();
        match frame["method"].as_str() {
            Some("test/note") => {
                let note = json!({"jsonrpc": "2.0", "method": "test/note", "params": {"conn": id}});
                write
                    .write_all(format!("{note}\n").as_bytes())
                    .await
                    .unwrap();
                let result = json!({"jsonrpc": "2.0", "id": frame["id"], "result": null});
                write
                    .write_all(format!("{result}\n").as_bytes())
                    .await
                    .unwrap();
            }
            _ => {
                let result = json!({"jsonrpc": "2.0", "id": frame["id"], "result": {"conn": id}});
                write
                    .write_all(format!("{result}\n").as_bytes())
                    .await
                    .unwrap();
            }
        }
    }
}

async fn endpoint() -> Endpoint {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let port = listener.local_addr().unwrap().port();
    let served = Arc::new(Mutex::new(Vec::new()));
    let seen = served.clone();
    // Accepting ends with the test, which drops the runtime and the listener.
    tokio::spawn(async move {
        let mut next = 0;
        while let Ok((stream, _)) = listener.accept().await {
            next += 1;
            let id = next;
            seen.lock().await.push(id);
            let (read, write) = stream.into_split();
            tokio::spawn(serve(read, write, id));
        }
    });
    Endpoint { port, served }
}

async fn notification(stream: &mut tokio::sync::mpsc::Receiver<Notification>) -> Notification {
    tokio::time::timeout(Duration::from_secs(5), stream.recv())
        .await
        .expect("the session's notification arrived")
        .expect("the session's stream is open")
}

#[tokio::test]
async fn two_sessions_of_one_workspace_share_one_endpoint_and_stay_separate() {
    isolate_home();
    let launch = launch_in(Path::new("/workspace"));
    let endpoint = endpoint().await;
    register(&launch, endpoint.port);

    let first = connect(&launch).await.expect("first session");
    let second = connect(&launch).await.expect("second session");
    // One process served both, through one connection each.
    assert_eq!(*endpoint.served.lock().await, vec![1, 2]);

    let first_ping = first.client.request("test/ping", json!({})).await.unwrap();
    let second_ping = second.client.request("test/ping", json!({})).await.unwrap();
    assert_eq!(first_ping["conn"], 1);
    assert_eq!(second_ping["conn"], 2);

    // A notification on one connection never reaches the other session.
    let mut first_notifications = first.notifications;
    let mut second_notifications = second.notifications;
    first.client.request("test/note", json!({})).await.unwrap();
    let note = notification(&mut first_notifications).await;
    assert_eq!(note.params["conn"], 1);
    assert_eq!(note.method, "test/note");
    assert!(
        tokio::time::timeout(Duration::from_millis(300), second_notifications.recv())
            .await
            .is_err(),
        "the other session saw a notification that was not its own"
    );
}

#[tokio::test]
async fn a_session_that_leaves_ends_only_its_own_connection() {
    isolate_home();
    let launch = launch_in(Path::new("/workspace"));
    let endpoint = endpoint().await;
    register(&launch, endpoint.port);

    let first = connect(&launch).await.expect("first session");
    let second = connect(&launch).await.expect("second session");
    // Leaving closes the session's own end of the transport, as at exit.
    first.client.close_stdin().await;
    assert!(tokio::time::timeout(Duration::from_secs(5), async {
        while endpoint.served.lock().await.len() < 2 {
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .is_ok());
    // The second session is untouched by the first one going.
    let value = second
        .client
        .request("test/ping", json!({}))
        .await
        .expect("the surviving session still answers");
    assert_eq!(value["conn"], 2);
}

#[tokio::test]
async fn a_workspace_with_no_endpoint_reports_that_rather_than_hanging() {
    isolate_home();
    // Nothing is registered, and this program cannot be started: the session
    // falls back to a child of its own instead of waiting forever.
    let launch = Launch {
        program: "/nonexistent/vibe-app-server".into(),
        args: Vec::new(),
        cwd: Some(PathBuf::from("/workspace")),
    };
    assert!(connect(&launch).await.is_err());
}

#[test]
fn a_workspace_and_its_installation_are_what_a_key_names() {
    isolate_home();
    let one = endpoint_key(&launch_in(Path::new("/workspace")));
    assert_eq!(one, endpoint_key(&launch_in(Path::new("/workspace"))));
    assert_ne!(one, endpoint_key(&launch_in(Path::new("/other"))));
    let mut other_install = launch_in(Path::new("/workspace"));
    other_install.program = "vibe-app-server-next".into();
    assert_ne!(one, endpoint_key(&other_install));
    assert_eq!(one.len(), 16);
    assert!(one.chars().all(|c| c.is_ascii_hexdigit()));
}
