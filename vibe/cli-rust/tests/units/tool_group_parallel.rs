//! A tool group whose calls overlapped says the calls ran in parallel.

use serde_json::{json, Value};
use vibe_rs::transcript::Transcript;

use crate::common::entries::{self, assistant, reasoning};
use crate::support::live;

fn call(id: &str, created: u64, updated: u64) -> Value {
    entries::effect(id, "shell", "completed")
        .set("createdAt", created)
        .set("updatedAt", updated)
        .json()
}

fn reply(id: &str) -> Value {
    assistant(id, "Done.").json()
}

fn header(transcript: &Transcript) -> String {
    transcript.entry(0).unwrap().group.expect("groups").label()
}

#[test]
fn calls_started_together_read_as_parallel() {
    let batched = live(&[
        call("e1", 10_000, 11_000),
        call("e2", 10_000, 15_000),
        call("e3", 10_000, 12_000),
        reply("m1"),
    ]);

    assert_eq!(header(&batched), "Ran 3 commands in parallel · 5s");
}

#[test]
fn a_partial_overlap_still_reads_as_parallel() {
    let batched = live(&[
        call("e1", 10_000, 12_000),
        call("e2", 11_000, 13_000),
        call("e3", 20_000, 21_000),
        reply("m1"),
    ]);

    assert_eq!(header(&batched), "Ran 3 commands in parallel · 11s");
}

#[test]
fn calls_run_one_after_the_other_stay_plain() {
    let sequential = live(&[
        call("e1", 10_000, 11_000),
        call("e2", 11_000, 12_000),
        call("e3", 12_000, 13_000),
        reply("m1"),
    ]);

    assert_eq!(header(&sequential), "Ran 3 commands · 3s");
}

#[test]
fn rebuilt_history_without_a_real_end_never_reads_as_parallel() {
    let rebuilt = live(&[
        call("e1", 10_000, 10_000),
        call("e2", 10_000, 10_000),
        reply("m1"),
    ]);

    assert_eq!(header(&rebuilt), "Ran 2 commands");
}

#[test]
fn the_reasoning_segment_follows_the_parallel_marker() {
    let mut traced = Transcript::main();
    traced.set_show_reasoning(true);
    for entry in [
        reasoning("r1", "Running both checks at once.").json(),
        call("e1", 10_000, 11_000),
        call("e2", 10_000, 12_000),
        reply("m1"),
    ] {
        traced.add(&json!({ "entry": entry }));
    }

    assert_eq!(
        header(&traced),
        "Ran 2 commands in parallel, thought (1 line) · 2s"
    );
}
