//! Incremental Rust business core. Production still uses the existing Python chain.
#![forbid(unsafe_code)]

pub mod broadcast;
pub mod completion;
pub mod conversation;
pub mod extraction;
pub mod guard;
pub mod gift_reaction;
pub mod history_search;
pub mod host;
pub mod knowledge;
pub mod memory;
mod recall_visibility;
pub mod rpc;
pub mod runtime;
pub mod thinking;
pub mod vector_store;
