//! The `lupabench` command line. See `lupabench help`.

mod experiment;

use experiment::Selection;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use lupabench::case::{CASE_FORMAT, CaseDoc, Config, Evaluated, evaluate, load};
use lupabench::corpus;
use lupabench::judge::{Tolerances, Verdict};
use lupabench::ledger::{
    BASELINE_FORMAT, Baseline, Change, LEDGER_FORMAT, Ledger, RunInfo, changes, gate, improved,
};
use lupabench::protocol::{Adapter, Envelope, Request, Response};
use lupabench::suite::{self, Inputs};

const HELP: &str = "\
lupabench: replay real CAD histories in a kernel and judge them against the reference B-rep.

USAGE:
  lupabench fetch deepcad --cache DIR
  lupabench fetch abc --cache DIR --chunk 0000
  lupabench list --corpus DIR [--split dev|holdout|all] [--count N] [--seed S]
  lupabench convert FILE [--id ID]
  lupabench hello --adapter CMD
  lupabench case --corpus DIR --id ID --adapter CMD [--output DIR]
                 [--build ID] [--reference-build ID] [run options]
  lupabench run --corpus DIR --adapter CMD --output DIR [run options]
                [--split dev|holdout|all] [--count N] [--seed S] [--jobs J]
                [--baseline FILE]
  lupabench merge --suite DIR --output DIR SHARD_LEDGER ...
  lupabench gate --ledger FILE --baseline FILE
  lupabench changes --before FILE|strict --after LEDGER
  lupabench baseline --ledger FILE --output FILE

For run, list and case, substitute --suite DIR for --corpus DIR to use a verified
suite manifest. Optional --shard INDEX/TOTAL partitions the selected suite
after sampling, starting at index 0.

RUN OPTIONS:
  --reference-adapter CMD   reads the reference STEP (default: the adapter itself)
  --abc DIR                 ABC STEP directory; without it the reference is the dataset's box
  --timeout-ms MS           per adapter request (default 60000)
  --deflection REL          mesh deflection relative to the part diagonal (default 1e-3)

`case` runs one case again and prints its row. With --output it keeps the request that
the adapter got, or all requests of a job. With --build and --reference-build it stops when an adapter is not the
one that a ledger names as its build or its reader_digest. The first digits are enough. `changes` lists as JSON what differs from another ledger, from a baseline,
or from a kernel that gets every case right (strict).

The default split is `dev`: the held-out split is never run unless asked for,
and its cases never get repro bundles.
At most 6 jobs run at once. Results, caches and repro bundles hold dataset
content: keep them out of version control.
";

const MAX_JOBS: usize = 6;

struct Args {
    positional: Vec<String>,
    flags: BTreeMap<String, String>,
}

impl Args {
    fn parse(raw: Vec<String>) -> Result<Self, String> {
        let mut positional = Vec::new();
        let mut flags = BTreeMap::new();
        let mut it = raw.into_iter();
        while let Some(a) = it.next() {
            if let Some(name) = a.strip_prefix("--") {
                let value = it.next().ok_or_else(|| format!("--{name} needs a value"))?;
                flags.insert(name.to_owned(), value);
            } else {
                positional.push(a);
            }
        }
        Ok(Self { positional, flags })
    }

    fn get(&self, name: &str) -> Option<&str> {
        self.flags.get(name).map(String::as_str)
    }

    fn need(&self, name: &str) -> Result<&str, String> {
        self.get(name)
            .ok_or_else(|| format!("--{name} is required"))
    }

    fn number<T: std::str::FromStr>(&self, name: &str, default: T) -> Result<T, String> {
        self.get(name).map_or(Ok(default), |v| {
            v.parse()
                .map_err(|_| format!("--{name}: not a number: {v}"))
        })
    }
}

fn read_json<T: serde::de::DeserializeOwned>(path: &Path) -> Result<T, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    serde_json::from_str(&text).map_err(|e| format!("{}: {e}", path.display()))
}

fn write_json<T: serde::Serialize>(path: &Path, value: &T) -> Result<(), String> {
    let text = serde_json::to_string_pretty(value).map_err(|e| e.to_string())?;
    std::fs::write(path, text + "\n").map_err(|e| format!("{}: {e}", path.display()))
}

fn config(args: &Args) -> Result<Config, String> {
    let tolerances = Tolerances {
        deflection: args.number("deflection", Tolerances::default().deflection)?,
        ..Tolerances::default()
    };
    if !tolerances.deflection.is_finite() || tolerances.deflection <= 0. {
        return Err("deflection must be positive and finite".into());
    }
    Ok(Config {
        adapter: Adapter::parse(args.need("adapter")?)?,
        kernel: None,
        reference_adapter: args
            .get("reference-adapter")
            .map(Adapter::parse)
            .transpose()?,
        abc: args.get("abc").map(PathBuf::from),
        tolerances,
        timeout: Duration::from_millis(args.number("timeout-ms", 60_000)?),
    })
}

struct Kernel {
    name: String,
    version: String,
}

impl std::fmt::Display for Kernel {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} {}", self.name, self.version)
    }
}

fn hello(adapter: &Adapter) -> Result<Kernel, String> {
    match adapter.call(&Request::Hello, Duration::from_secs(30)) {
        Ok(Response::Hello {
            kernel, version, ..
        }) => Ok(Kernel {
            name: kernel,
            version,
        }),
        Ok(other) => Err(format!("adapter answered hello with {other:?}")),
        Err(failure) => Err(format!("adapter hello failed: {failure:?}")),
    }
}

/// Write a repro bundle: the converted history, the request sent and the
/// row. Bundles hold dataset content and stay with the results.
fn write_repro(dir: &Path, evaluated: &Evaluated) -> Result<(), String> {
    let dir = dir.join(evaluated.row.id.replace('/', "_"));
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    if let Some(history) = &evaluated.history {
        write_json(
            &dir.join("case.json"),
            &CaseDoc {
                format: CASE_FORMAT.to_owned(),
                history: history.clone(),
                reference_box: None,
            },
        )?;
    }
    if !evaluated.requests.is_empty() {
        // One line for each.
        let lines: Result<String, String> = evaluated.requests.iter().map(Envelope::line).collect();
        std::fs::write(dir.join("request.json"), lines?).map_err(|e| e.to_string())?;
    }
    write_json(&dir.join("row.json"), &evaluated.row)
}

fn run(args: &Args) -> Result<ExitCode, String> {
    let selection = Selection::new(args)?;
    let output = PathBuf::from(args.need("output")?);
    let jobs: usize = args.number("jobs", 4)?;
    if jobs == 0 || jobs > MAX_JOBS {
        return Err(format!("--jobs must be 1 to {MAX_JOBS}"));
    }
    let mut config = config(args)?;
    // An adapter may prepare itself in its first answer, so its build is read after that.
    let (kernel, build) = if selection.inputs.is_some() || config.abc.is_some() {
        experiment::pin_program(&mut config.adapter)?;
        if let Some(reader) = &mut config.reference_adapter {
            experiment::pin_program(reader)?;
        }
        let kernel = hello(&config.adapter)?;
        (kernel, Some(experiment::fingerprint(&config.adapter)?))
    } else {
        experiment::pin_if_possible(&mut config.adapter)?
    };
    config.kernel = Some(kernel.name.clone());
    let cases = &selection.files;
    let suite_kind = selection.inputs.as_ref().map(|i| i.suite);
    eprintln!(
        "lupabench: {} cases, {jobs} jobs, kernel {kernel}",
        cases.len()
    );
    if suite_kind.is_some() && output.exists() {
        return Err("choose a new output directory for this suite run".into());
    }
    let pinned = build.as_deref().filter(|_| suite_kind.is_some());
    let (reference, experiment) = selection.settings(&config, &kernel, pinned)?;
    let repros = output.join("repros");
    std::fs::create_dir_all(&repros).map_err(|e| format!("{}: {e}", repros.display()))?;

    let next = AtomicUsize::new(0);
    let rows = Mutex::new(Vec::with_capacity(cases.len()));
    std::thread::scope(|scope| {
        for _ in 0..jobs {
            scope.spawn(|| {
                loop {
                    let i = next.fetch_add(1, Ordering::Relaxed);
                    let Some(file) = cases.get(i) else { break };
                    let evaluated = suite_kind.map_or_else(
                        || evaluate(file, &config),
                        |kind| suite::evaluate(file, kind, &config),
                    );
                    // Held-out cases are scored, never inspected: they go
                    // into the ledger's aggregate and get no repro bundle.
                    if !corpus::is_holdout(&file.id)
                        && !matches!(
                            evaluated.row.verdict,
                            Verdict::Match
                                | Verdict::MatchLoose
                                | Verdict::UnsupportedFeature
                                | Verdict::ReferenceInvalid
                        )
                        && let Err(e) = write_repro(&repros, &evaluated)
                    {
                        eprintln!("lupabench: repro for {}: {e}", file.id);
                    }
                    if (i + 1).is_multiple_of(50) {
                        eprintln!("lupabench: {} / {}", i + 1, cases.len());
                    }
                    if let Ok(mut rows) = rows.lock() {
                        rows.push(evaluated.row);
                    }
                }
            });
        }
    });
    let rows = rows
        .into_inner()
        .map_err(|_| "a worker panicked".to_owned())?;
    let ledger = Ledger::new(
        RunInfo {
            corpus: selection.name,
            split: selection.split,
            seed: selection.seed,
            count: selection.count,
            kernel: kernel.to_string(),
            reference,
            experiment,
            build,
        },
        rows,
    );
    finish(args, &output, &ledger)
}

fn finish(args: &Args, output: &Path, ledger: &Ledger) -> Result<ExitCode, String> {
    write_json(&output.join("ledger.json"), ledger)?;
    let report = ledger.markdown();
    std::fs::write(output.join("summary.md"), &report).map_err(|e| e.to_string())?;
    print!("{report}");
    if let Some(path) = args.get("baseline") {
        return Ok(report_gate(ledger, &read_json(Path::new(path))?));
    }
    Ok(ExitCode::SUCCESS)
}

fn report_gate(ledger: &Ledger, baseline: &Baseline) -> ExitCode {
    match gate(ledger, baseline) {
        Ok(()) => {
            eprintln!(
                "lupabench gate: pass ({} baseline cases, {} better than the baseline)",
                baseline.cases.len(),
                improved(ledger, baseline)
            );
            ExitCode::SUCCESS
        }
        Err(failures) => {
            for f in &failures {
                eprintln!("lupabench gate: {f}");
            }
            eprintln!("lupabench gate: {} regressions", failures.len());
            ExitCode::FAILURE
        }
    }
}

/// Run one case again.
fn case(args: &Args) -> Result<(), String> {
    let id = args.need("id")?;
    let mut config = config(args)?;
    for (name, option, adapter) in [
        ("adapter", "build", Some(&mut config.adapter)),
        (
            "reference adapter",
            "reference-build",
            config.reference_adapter.as_mut(),
        ),
    ] {
        let Some(build) = args.get(option) else {
            continue;
        };
        let adapter = adapter.ok_or("--reference-build needs --reference-adapter")?;
        experiment::pin_program(adapter)?;
        let found = experiment::fingerprint(adapter)?;
        if build.len() < 8 || !found.starts_with(build) {
            return Err(format!("the {name} is build {found:.12} and not {build}"));
        }
    }
    let find = |root: &str, files: Vec<corpus::CaseFile>| {
        let found = files.into_iter().find(|c| c.id == id);
        found.ok_or_else(|| format!("no case {id} under {root}"))
    };
    let evaluated = match (args.get("suite"), args.get("corpus")) {
        (Some(root), None) => {
            let (inputs, files) = Inputs::open(Path::new(root))?;
            let file = find(root, files)?;
            inputs.verify(std::slice::from_ref(&file))?;
            match &config.reference_adapter {
                Some(_) if inputs.suite.is_analytic() => {
                    return Err("this suite uses analytic references".into());
                }
                None if inputs.suite.needs_reader() => {
                    return Err("this suite requires --reference-adapter".into());
                }
                _ => (),
            }
            suite::evaluate(&file, inputs.suite, &config)
        }
        (None, Some(root)) => evaluate(&find(root, corpus::list(Path::new(root))?)?, &config),
        _ => return Err("choose exactly one of --suite or --corpus".into()),
    };
    if let Some(output) = args.get("output") {
        if corpus::is_holdout(id) {
            return Err("a held-out case is never kept".into());
        }
        write_repro(Path::new(output), &evaluated)?;
    }
    let row = serde_json::to_string_pretty(&evaluated.row).map_err(|e| e.to_string())?;
    println!("{row}");
    Ok(())
}

/// What `changes` prints.
#[derive(serde::Serialize)]
struct Comparison {
    format: &'static str,
    /// How many cases the later run has.
    cases: usize,
    /// Whether the grades before are known. Without them a new wrong answer can hide
    /// behind a verdict that did not change.
    graded: bool,
    changes: Vec<Change>,
}

fn list_changes(args: &Args) -> Result<(), String> {
    let after: Ledger = read_json(Path::new(args.need("after")?))?;
    if after.run.split != "dev" {
        return Err("only development cases are listed".into());
    }
    let before = args.need("before")?;
    let before: Baseline = if before == "strict" {
        Baseline::strict(&after)
    } else {
        let path = Path::new(before);
        let found: serde_json::Value = read_json(path)?;
        match found["format"].as_str() {
            Some(LEDGER_FORMAT) => Baseline::try_of(&read_json(path)?)?,
            // Read again, because a value has lost any case that is there twice.
            Some(BASELINE_FORMAT) => read_json(path)?,
            _ => return Err(format!("{before}: neither a ledger nor a baseline")),
        }
    };
    let ids = || after.rows.iter().map(|row| &row.id);
    if ids()
        .chain(before.cases.keys())
        .any(|id| corpus::is_holdout(id))
    {
        return Err("a held-out case is never listed".into());
    }
    if after.run.count != before.run.count || ids().any(|id| !before.cases.contains_key(id)) {
        return Err("the two runs did not select the same cases".into());
    }
    let list = Comparison {
        format: "lupabench.changes/1",
        cases: after.rows.len(),
        graded: before.grades.is_some(),
        changes: changes(&after, &before)?,
    };
    let text = serde_json::to_string_pretty(&list).map_err(|e| e.to_string())?;
    println!("{text}");
    Ok(())
}

fn main_inner() -> Result<ExitCode, String> {
    let mut raw: Vec<String> = std::env::args().skip(1).collect();
    if raw.is_empty() || raw[0] == "help" || raw[0] == "--help" {
        print!("{HELP}");
        return Ok(ExitCode::SUCCESS);
    }
    let command = raw.remove(0);
    let args = Args::parse(raw)?;
    match command.as_str() {
        "fetch" => {
            let cache = PathBuf::from(args.need("cache")?);
            let dir = match args.positional.first().map(String::as_str) {
                Some("deepcad") => corpus::fetch_deepcad(&cache)?,
                Some("abc") => corpus::fetch_abc_step_chunk(&cache, args.need("chunk")?)?,
                _ => return Err("fetch deepcad|abc".to_owned()),
            };
            println!("{}", dir.display());
        }
        "list" => {
            for c in Selection::new(&args)?.files {
                println!("{}", c.id);
            }
        }
        "convert" => {
            let path = PathBuf::from(args.positional.first().ok_or("convert FILE")?);
            let id = args.get("id").map_or_else(
                || {
                    path.file_stem()
                        .map(|s| s.to_string_lossy().into_owned())
                        .unwrap_or_default()
                },
                str::to_owned,
            );
            let text =
                std::fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
            let case = load(&id, &text).map_err(|e| e.to_string())?;
            let doc = CaseDoc {
                format: CASE_FORMAT.to_owned(),
                history: case.history,
                reference_box: case.reference_box,
            };
            println!(
                "{}",
                serde_json::to_string_pretty(&doc).map_err(|e| e.to_string())?
            );
        }
        "hello" => println!("{}", hello(&Adapter::parse(args.need("adapter")?)?)?),
        "case" => case(&args)?,
        "changes" => list_changes(&args)?,
        "run" => return run(&args),
        "merge" => {
            let ledger = experiment::merge(&args)?;
            let output = Path::new(args.need("output")?);
            std::fs::create_dir(output).map_err(|e| e.to_string())?;
            return finish(&args, output, &ledger);
        }
        "gate" => {
            let ledger: Ledger = read_json(Path::new(args.need("ledger")?))?;
            let baseline: Baseline = read_json(Path::new(args.need("baseline")?))?;
            return Ok(report_gate(&ledger, &baseline));
        }
        "baseline" => {
            let ledger: Ledger = read_json(Path::new(args.need("ledger")?))?;
            write_json(Path::new(args.need("output")?), &Baseline::try_of(&ledger)?)?;
        }
        other => return Err(format!("unknown command {other}; see `lupabench help`")),
    }
    Ok(ExitCode::SUCCESS)
}

fn main() -> ExitCode {
    main_inner().unwrap_or_else(|e| {
        eprintln!("lupabench: {e}");
        ExitCode::from(2)
    })
}
