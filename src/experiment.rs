//! CLI selection and qualification settings shared by list, run and sharded runs.
use lupabench::case::Config;
use lupabench::corpus::{self, CaseFile, Split};
use lupabench::judge::Tolerances;
use lupabench::ledger::Experiment;
use lupabench::suite::{self, Inputs, Suite};
use std::path::Path;

use super::{Args, Kernel, hello};

/// Pin the path used for both hashing and process launch. If an executable
/// cannot be started, fail the run instead of searching for a different build.
pub fn pin_program(adapter: &mut lupabench::protocol::Adapter) -> Result<(), String> {
    let program = adapter.command.first_mut().ok_or("empty command")?;
    if Path::new(program).components().count() == 1 {
        let path = std::env::var_os("PATH").ok_or("PATH unset")?;
        let file = std::env::split_paths(&path)
            .map(|dir| dir.join(&*program))
            .find(|file| {
                #[cfg(unix)]
                {
                    use std::os::unix::fs::PermissionsExt;
                    file.metadata()
                        .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
                }
                #[cfg(not(unix))]
                file.is_file()
            })
            .ok_or("executable adapter missing from PATH")?;
        let path = std::path::absolute(file).map_err(|e| e.to_string())?;
        path.to_str()
            .ok_or("non-UTF8 adapter path")?
            .clone_into(program);
    }
    Ok(())
}

/// Ask an adapter for its kernel, and say which build it is. The adapter is pinned, unless it
/// cannot be found or started that way: then it runs as it is, and the ledger names no build.
/// Only for a run whose results do not depend on the build.
pub fn pin_if_possible(
    adapter: &mut lupabench::protocol::Adapter,
) -> Result<(Kernel, Option<String>), String> {
    let mut pinned = adapter.clone();
    // A program with this name can be there and not start, where the next one does.
    if pin_program(&mut pinned).is_ok()
        && let Ok(kernel) = hello(&pinned)
    {
        *adapter = pinned;
        return Ok((kernel, fingerprint(adapter).ok()));
    }
    Ok((hello(adapter)?, None))
}

/// A trusted adapter identifies the underlying kernel first, before any role
/// or wrapper suffix. Common OCCT spellings all denote the same kernel.
fn family(kernel: &Kernel) -> String {
    let name = kernel.name.to_ascii_lowercase();
    let compact: String = name.chars().filter(char::is_ascii_alphanumeric).collect();
    if compact.starts_with("occt") || compact.starts_with("opencascade") {
        return "occt".to_owned();
    }
    name.split(|c: char| !c.is_alphanumeric())
        .find(|s| !s.is_empty())
        .unwrap_or_default()
        .to_owned()
}

/// Include missing references (empty lists), order, part boundaries and
/// history bytes, independent of the cache root used by each machine.
fn abc_digest(root: &Path, cases: &[CaseFile]) -> Result<String, String> {
    let mut selected = Vec::with_capacity(cases.len());
    for case in cases {
        let hash = |path: &Path| {
            std::fs::read(path)
                .map(|data| suite::digest(&data))
                .map_err(|e| format!("cannot fingerprint {}: {e}", case.id))
        };
        let files = corpus::abc_step_files(root, &case.id)
            .iter()
            .map(|p| hash(p))
            .collect::<Result<Vec<_>, _>>()?;
        selected.push((&case.id, hash(&case.path)?, files));
    }
    let bytes = serde_json::to_vec(&selected).map_err(|e| e.to_string())?;
    Ok(suite::digest(&bytes))
}

/// Hash executable and command arguments, including file-backed adapter scripts.
pub fn fingerprint(adapter: &lupabench::protocol::Adapter) -> Result<String, String> {
    let mut hashes = Vec::new();
    for (i, arg) in adapter.command.iter().enumerate() {
        let file = Path::new(arg);
        if i == 0 || file.is_file() {
            let bytes = std::fs::read(file).map_err(|e| format!("adapter fingerprint: {e}"))?;
            hashes.push(format!("file:{}", suite::digest(&bytes)));
        } else {
            hashes.push(format!("arg:{}", suite::digest(arg.as_bytes())));
        }
    }
    Ok(suite::digest(hashes.join("\n").as_bytes()))
}

pub struct Selection {
    pub name: String,
    pub inputs: Option<Inputs>,
    pub files: Vec<CaseFile>,
    pub shard: Option<(usize, usize)>,
    pub split: String,
    pub count: Option<usize>,
    pub seed: u64,
}

impl Selection {
    pub fn new(args: &Args) -> Result<Self, String> {
        let split = args.get("split").unwrap_or("dev");
        let seed = args.number("seed", 1)?;
        let count = args
            .get("count")
            .map(str::parse)
            .transpose()
            .map_err(|_| "--count: not a number")?;
        let (name, inputs, all) = match (args.get("suite"), args.get("corpus")) {
            (Some(dir), None) => {
                let (inputs, files) = Inputs::open(Path::new(dir))?;
                (inputs.suite.label().to_owned(), Some(inputs), files)
            }
            (None, Some(dir)) => (dir.to_owned(), None, corpus::list(Path::new(dir))?),
            _ => return Err("choose exactly one of --suite or --corpus".into()),
        };
        let mut files = corpus::select(&all, Split::parse(split)?, count, seed);
        if inputs.is_some() && (files.is_empty() || count.is_some_and(|n| n != files.len())) {
            return Err("suite selection is empty or smaller than requested".into());
        }
        let shard = if let Some(spec) = args.get("shard") {
            let (i, n) = spec.split_once('/').ok_or("expected --shard INDEX/TOTAL")?;
            let i: usize = i.parse().map_err(|_| "bad shard index")?;
            let n: usize = n.parse().map_err(|_| "bad shard total")?;
            if inputs.is_none() || i >= n || n > files.len() {
                return Err(
                    "sharding needs a suite and 0 <= index < total <= selected count".into(),
                );
            }
            files = files.into_iter().skip(i).step_by(n).collect();
            Some((i, n))
        } else {
            None
        };
        Ok(Self {
            name,
            inputs,
            files,
            shard,
            split: split.to_owned(),
            count,
            seed,
        })
    }

    pub fn settings(
        &self,
        config: &Config,
        kernel: &Kernel,
        build: Option<&str>,
    ) -> Result<(String, Option<Experiment>), String> {
        let reader = config.reference_adapter.as_ref().map(hello).transpose()?;
        let kind = self.inputs.as_ref().map(|i| i.suite);
        let reader_digest = match (&config.reference_adapter, &config.abc) {
            (Some(adapter), _) => Some(fingerprint(adapter)?),
            (None, Some(_)) => Some(fingerprint(&config.adapter)?),
            _ => None,
        };
        if let Some(inputs) = &self.inputs {
            if config.abc.is_some() {
                return Err("a suite specifies its own references".into());
            }
            match (inputs.suite, reader.as_ref()) {
                (kind, None) if !kind.needs_reader() => (),
                (kind, Some(_)) if kind.is_analytic() => {
                    return Err("this suite uses analytic references".into());
                }
                (_, None) => return Err("this suite requires --reference-adapter".into()),
                (_, Some(other))
                    if family(other).is_empty()
                        || family(kernel).is_empty()
                        || family(other) == family(kernel)
                        || build == reader_digest.as_deref() =>
                {
                    return Err("use a different kernel for the reference".into());
                }
                _ => (),
            }
            inputs.verify(&self.files)?;
        } else if reader.is_some() && config.abc.is_none() {
            return Err("--reference-adapter requires --abc or a suite".into());
        }
        let reference = match kind {
            Some(_) if reader.is_none() => "analytic",
            None if config.abc.is_none() => "box",
            _ => "brep",
        };
        // Keep legacy box baselines usable only under their original settings.
        if reference == "box"
            && config.tolerances == Tolerances::default()
            && config.timeout == std::time::Duration::from_secs(60)
        {
            return Ok((reference.into(), None));
        }
        let spec = Experiment {
            suite: kind.map_or_else(|| "legacy/replay".to_owned(), |k| k.label().to_owned()),
            manifest: match &config.abc {
                Some(abc) => Some(abc_digest(abc, &self.files)?),
                None => self.inputs.as_ref().map(|i| i.digest.clone()),
            },
            reader: reader.map_or_else(
                || {
                    if kind.is_some() {
                        "analytic".into()
                    } else if reference == "box" {
                        "box".into()
                    } else {
                        format!("self-read {kernel}")
                    }
                },
                |r| r.to_string(),
            ),
            reader_digest,
            // An import is meshed at another fineness since revision 2. Every other
            // case is judged as before.
            judge: if kind == Some(Suite::External) {
                "lupabench.judge/2".into()
            } else {
                "lupabench.judge/1".into()
            },
            deflection: config.tolerances.deflection.to_string(),
            timeout_ms: config.timeout.as_millis(),
            shard: self.shard,
        };
        Ok((reference.into(), Some(spec)))
    }
}

/// Merge only complete, disjoint partitions from the very same build and manifest.
pub fn merge(args: &Args) -> Result<lupabench::ledger::Ledger, String> {
    use lupabench::ledger::{LEDGER_FORMAT, Ledger};
    let (inputs, files) = Inputs::open(Path::new(args.need("suite")?))?;
    let n = args.positional.len();
    if n == 0 {
        return Err("provide shard ledgers".into());
    }
    let mut seen = vec![false; n];
    let mut expected = None;
    let mut rows = Vec::new();
    let mut selected = Vec::new();
    for path in &args.positional {
        let mut part: Ledger = super::read_json(Path::new(path))?;
        let spec = part
            .run
            .experiment
            .as_mut()
            .ok_or("missing suite identity")?;
        let (i, total) = spec.shard.take().ok_or("missing shard identity")?;
        if total != n
            || i >= n
            || seen[i]
            || part.format != LEDGER_FORMAT
            || spec.manifest.as_deref() != Some(inputs.digest.as_str())
            || spec.suite != inputs.suite.label()
        {
            return Err("incomplete, duplicate or incompatible shards".into());
        }
        if let Some(run) = &expected {
            if run != &part.run {
                return Err("different shard settings".into());
            }
        } else {
            selected = corpus::select(
                &files,
                Split::parse(&part.run.split)?,
                part.run.count,
                part.run.seed,
            );
            if n > selected.len() || part.run.count.is_some_and(|k| k != selected.len()) {
                return Err("invalid merged selection".into());
            }
            expected = Some(part.run.clone());
        }
        seen[i] = true;
        if !part
            .rows
            .iter()
            .map(|r| &r.id)
            .eq(selected.iter().skip(i).step_by(n).map(|f| &f.id))
        {
            return Err("incorrect case membership in shard".into());
        }
        rows.extend(part.rows);
    }
    Ok(Ledger::new(expected.ok_or("no shards")?, rows))
}
