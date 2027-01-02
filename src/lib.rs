//! lupabench: a real-part qualification suite for B-rep kernels.
//!
//! It replays real CAD feature histories in a kernel under test, through an
//! adapter subprocess ([`protocol`]), and judges each result against the
//! B-rep the reference kernel produced, with no kernel of its own
//! ([`judge`]). See `docs/design.md`.

pub mod case;
pub mod corpus;
pub mod deepcad;
pub mod geom;
pub mod history;
pub mod job;
pub mod job_report;
pub mod judge;
pub mod ledger;
pub mod measure;
pub mod mesh;
pub mod protocol;
pub mod shapes;
pub mod suite;
