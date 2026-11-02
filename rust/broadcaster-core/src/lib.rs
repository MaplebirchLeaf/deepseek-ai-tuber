//! Incremental Rust business core. Production still uses the existing Python chain.
#![forbid(unsafe_code)]

pub mod completion;
pub mod conversation;
pub mod guard;
pub mod memory;
pub mod runtime;
