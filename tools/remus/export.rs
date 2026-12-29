//! Optional example for a separately built remus-lupabench-adapter checkout.
//! Reads one v1 history and writes its STEP representation to stdout.
use remus_lupabench_adapter::lumps::{Lumps, lumps};
use remus_lupabench_adapter::protocol::{HISTORY_FORMAT, History};
use remus_lupabench_adapter::replay::replay;
use remus_topology::Topology;

fn main() -> Result<(), String> {
    let history: History = serde_json::from_reader(std::io::stdin()).map_err(|e| e.to_string())?;
    if history.format != HISTORY_FORMAT {
        return Err("unsupported history".into());
    }
    let mut topo = Topology::new();
    let solid = replay(&mut topo, &history).map_err(|e| format!("{e:?}"))?;
    let pieces = match lumps(&mut topo, solid)? {
        Lumps::Pieces(pieces) if !pieces.is_empty() => pieces,
        Lumps::Pieces(_) => return Err("empty result".into()),
        Lumps::Defect(reason) => return Err(reason),
    };
    let step = remus_io::step::write_step(&topo, &pieces).map_err(|e| e.to_string())?;
    print!("{step}");
    Ok(())
}
