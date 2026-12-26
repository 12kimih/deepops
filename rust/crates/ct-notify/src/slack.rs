//! The one client for Slack's Web API, for every tool that tells people something.
//!
//! A message the bot keeps up to date ([`Slack::keep`]) is marked with Slack's message metadata
//! and found in the channel's history, never only through what the caller kept: a record that was
//! lost posted a second copy beside the first. Its body shows the latest, its thread every record
//! before ([`Slack::append`], [`Slack::revise`]), which nothing edits or deletes.
//!
//! Every message in a channel goes through [`Slack::post`], and a top-level one says what it is
//! ([`Class`]), so no tool can open a new stream of messages unnoticed. A person is told only by
//! [`Slack::dm`], which the administrators' log ([`DailyLog`]) holds word for word.
//!
//! **A client tells nobody unless its maker says the cluster does** ([`Tells`]). One that tells
//! nobody cannot reach a person at all: the one thing that goes to Slack is a [`wire::Request`],
//! and there is none to be had for a call that would, whoever asks ([`wire::reaches_person`]).
//! `dm` then writes the notice into the log alone.
//!
//! Every call is bounded in time. One Slack limits the rate of is sent again once, after the wait
//! it names. One that got no answer is sent again only where that does nothing twice; a post
//! carries a mark of its own, and is sent again only when its channel holds no message with it.

mod channel;
mod client;
mod counts;
mod daily;
mod dm;
mod error;
mod keep;
mod mention;
mod message;
mod post;
pub mod text;
pub mod wire;

pub use channel::{Lacking, PinKind, Revision, Under};
pub use client::{Setup, Slack, Tells};
pub use counts::{Counts, Outcome};
pub use daily::{DailyLog, Logged, Reply, copies, dm_log_entry};
pub use dm::{Dm, Log, Sent};
pub use error::{Error, Undelivered};
pub use keep::{Keep, Page, Record};
pub use mention::{
    Mentions, mentioning, mentioning_closing, mentions, said, shows_alike, unmentioning,
};
pub(crate) use message::seconds;
pub use message::{Message, Own, marked};
pub use post::{Class, Post, fold_text};
pub(crate) use wire::as_said;

/// What the administrators' records say of a removal whose notice reached no one.
pub const UNTOLD: &str = "notice before it not delivered";
