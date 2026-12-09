# 0023 Shared App-Server Endpoint

## Decision

One app server serves every terminal session of one workspace, instead of one
app server per session.

- A shared endpoint is a `vibe-app-server --shared-endpoint` process listening
  on loopback TCP. It registers itself in `$VIBE_HOME/active/mux/<key>.json`
  (pid, port, token, workspace) and holds `<key>.lock` for its life; a
  registration whose lock is free is stale and is removed.
- `<key>` hashes the workspace directory and how the server is launched
  (`Launch` program and args). Sessions whose directory or installation differ
  never share: project config, plugins and harness files are resolved once per
  process from its own directory.
- A client connects, proves it may by sending the registration's token on the
  first line, and then speaks the plain stdio protocol. One connection is one
  session: no channel ids, no multiplex envelope.
- The first client with no live endpoint starts one, detached (own process
  group, no parent-death signal, no inherited terminal), and waits for its
  registration. Every client, that one included, then connects.

**Failure domain.** One workspace, one process, one crash domain: a crash ends
every session attached to that workspace, and nothing else. Because this is now
the default for everyone, it is the counterpart a user accepts by not opting
out: a workspace that cannot afford one restart sets `VIBE_SHARED_APP_SERVER=0`. A pool of two or
more endpoints shrinks that radius but re-pays the 133 MiB per-process base the
sharing exists to remove, so the domain is one endpoint per workspace, with a
pool reconsidered only if a workspace cannot carry a single restart. A lost
session is not lost work: journals on disk (0006) resume with `--continue`.

**Trust between channels.** Each connection gets its own `HarnessProcess`:
config stack, plugin views, MCP pool, tool runtime, approvals, cancellation and
resume are per connection. What is shared is `ProcessServices` alone (0019),
which every multiplexed server already shares. No wire method addresses another
connection, and a closed socket cancels that connection's sessions only.
Between OS users the token, the 0600 record and the 0700 directory exclude
readers; within one user this is the same boundary as the peer registry, which
can already read sessions and the keyring.

**Lifecycle.** The endpoint exits when its last connection closes, after
`VIBE_MUX_IDLE_MS` (default 0: at once, so nothing outlives the last session).
An endpoint that never got a connection, or whose spawning client died first,
exits on the same timer. A connection that sends no valid token within
`VIBE_MUX_HANDSHAKE_MS` is closed. No endpoint is killed by a client: it is
detached, and the last session's exit is what stops it.

**Sharing is the default.** Every session of a workspace shares its endpoint,
including a package install whose launcher exports `VIBE_APP_SERVER_BIN` to name
the installed app server: that backend is the installation the endpoint key
already names, so naming it does not exempt the session, and a session that
attached to nothing would pay the base again. Only two things refuse:

- `VIBE_SHARED_APP_SERVER=0` (`false`, `no`), the user's explicit opt-out.
- A backend that measures something: `VIBE_REPLAY_BIN`, `VIBE_REPLAY_FIXTURE`,
  or a diagnostic `VIBE_APP_SERVER_CMD`. A session attached to another
  measurement's endpoint would measure that endpoint's sessions, so these never
  share, whatever the flag says.

Other shapes keep their own processes: `vibe run-server`'s pool, `--agent-socket`
runs, and the desktop client's pool.

## Rationale

The per-process base is the cost (see `docs/session-memory.md`): a fresh server
is 133 MiB before it holds a conversation, and the conversation it holds is the
session's either way. Sharing removes the repeated base and nothing else, so the
sharing has to be a process boundary, not a client feature.

A connection per session, rather than a channel per session, keeps isolation
structural: a session cannot name another's stream because the transport has no
name for it, and the server counts its sessions with the sockets it holds.
Loopback TCP and a token, rather than a Unix socket, follow the peer registry:
asyncio serves no Unix socket on Windows, and a socket path under the Vibe home
can exceed macOS's 104-byte limit.

## Agent Guidance

- Server side: `vibe/app_server/_shared_endpoint.py` owns the registry, the
  acceptor and the exit; a connection's session comes from the same
  `create_channel` a multiplexed server uses. Never let one connection's
  failure cancel its peers.
- Client side: `vibe/cli-rust/src/server/shared.rs` owns discovery, the
  handshake, the detached spawn and the retry. A session that finds no endpoint
  falls back to a child of its own rather than failing.
- Add a shared-endpoint method to the wire contract only if it is about the
  endpoint itself (the handshake); session behavior stays in the session
  protocol (0009).

## Flag To User When

- A change makes sessions of different workspaces or installations share an
  endpoint.
- A change makes one connection able to see, cancel or answer another's
  sessions.
- A change leaves an endpoint running past its last connection, or makes a
  client kill one.
- A change moves state a channel should own into `ProcessServices` to make
  sharing cheaper.
