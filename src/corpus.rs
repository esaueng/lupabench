//! Corpora on disk: listing cases, the fixed held-out split, deterministic
//! selection, fetching into a cache outside version control, and locating
//! a case's reference STEP file.

use std::path::{Path, PathBuf};
use std::process::Command;

/// `SplitMix64` (Steele, Lea and Flood, 2014): one 64-bit state word, a Weyl
/// increment and a bijective finalizer. Every stream is keyed by an explicit
/// seed, so a selection or a probe set reproduces on any platform.
#[derive(Debug, Clone)]
pub struct SplitMix64 {
    state: u64,
}

const GOLDEN: u64 = 0x9e37_79b9_7f4a_7c15;

const fn finalize(mut z: u64) -> u64 {
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}

impl SplitMix64 {
    /// A stream from `seed`.
    #[must_use]
    pub const fn new(seed: u64) -> Self {
        Self { state: seed }
    }

    /// A stream keyed by a seed and a label, so independent draws never share
    /// a sequence.
    #[must_use]
    pub fn keyed(seed: u64, label: &str) -> Self {
        Self::new(seed ^ fnv1a(label))
    }

    /// The next 64 bits.
    pub const fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(GOLDEN);
        finalize(self.state)
    }

    /// Uniform in `[0, 1)`.
    #[allow(clippy::cast_precision_loss)]
    pub const fn next_f64(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 * (1.0 / (1_u64 << 53) as f64)
    }

    /// Uniform index in `0..len` (0 when `len` is 0).
    #[allow(clippy::cast_possible_truncation)]
    pub fn index(&mut self, len: usize) -> usize {
        if len == 0 {
            return 0;
        }
        ((u128::from(self.next_u64()) * len as u128) >> 64) as usize
    }
}

/// FNV-1a, 64 bits.
#[must_use]
pub fn fnv1a(text: &str) -> u64 {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in text.bytes() {
        h ^= u64::from(byte);
        h = h.wrapping_mul(0x0100_0000_01b3);
    }
    h
}

/// Salt of the held-out split. Changing it re-deals the split, which would
/// leak every case that has been looked at into the hidden set: never do.
const HOLDOUT_SALT: &str = "lupabench/holdout/v1/";

/// Which part of a corpus a run draws from.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Split {
    /// Every case outside the held-out split: free to inspect and fix.
    Dev,
    /// The fixed hidden tenth: scored, never inspected or used for fixing.
    Holdout,
    /// Everything (fixtures, full-corpus statistics).
    All,
}

impl Split {
    /// Parse `dev`, `holdout` or `all`.
    ///
    /// # Errors
    ///
    /// On any other name.
    pub fn parse(name: &str) -> Result<Self, String> {
        match name {
            "dev" => Ok(Self::Dev),
            "holdout" => Ok(Self::Holdout),
            "all" => Ok(Self::All),
            other => Err(format!("unknown split {other}: dev, holdout or all")),
        }
    }

    /// Whether case `id` belongs to this split.
    #[must_use]
    pub fn holds(self, id: &str) -> bool {
        match self {
            Self::All => true,
            Self::Dev => !is_holdout(id),
            Self::Holdout => is_holdout(id),
        }
    }
}

/// Whether `id` is in the fixed held-out tenth. Depends on the id alone,
/// so the split is the same for every corpus snapshot and every machine.
#[must_use]
pub fn is_holdout(id: &str) -> bool {
    fnv1a(&format!("{HOLDOUT_SALT}{id}")).is_multiple_of(10)
}

/// A case id as a message may name it. Nobody is told which cases are held out.
#[must_use]
pub fn shown(id: &str) -> &str {
    if is_holdout(id) { "(held out)" } else { id }
}

/// One case file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CaseFile {
    /// Canonical identifier ([`canonical_id`]): `<chunk>/<stem>` for a
    /// DeepCAD case however the corpus path is given, `<stem>` for a file
    /// in a flat directory of other names.
    pub id: String,
    /// The file.
    pub path: PathBuf,
}

fn collect_cases(
    dir: &Path,
    namespace: Option<&str>,
    cases: &mut Vec<CaseFile>,
) -> std::io::Result<()> {
    // Resolve the directory the same way whether it was passed directly
    // or discovered under its parent, including through a symlink.
    let canonical = std::fs::canonicalize(dir)?;
    let chunk = canonical.file_name().and_then(|n| n.to_str());
    for entry in std::fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        if path.extension().is_some_and(|e| e == "json")
            && path.is_file()
            && let Some(stem) = path.file_stem().and_then(|s| s.to_str())
        {
            // A nested custom corpus owns its existing namespace. Only
            // DeepCAD's eight-digit names identify a part across exports.
            let id = match namespace {
                Some(name) if !is_deepcad_stem(stem) => format!("{name}/{stem}"),
                _ => canonical_id(chunk, stem),
            };
            cases.push(CaseFile { id, path });
        }
    }
    Ok(())
}

/// Whether `name` is a DeepCAD chunk directory name: four ASCII digits.
fn is_chunk(name: &str) -> bool {
    name.len() == 4 && name.bytes().all(|b| b.is_ascii_digit())
}

fn is_deepcad_stem(stem: &str) -> bool {
    stem.len() == 8 && stem.bytes().all(|b| b.is_ascii_digit())
}

/// The canonical id of case file `stem` found in directory `chunk`: the
/// corpus root or the subdirectory it was listed in. In a chunk directory
/// (four digits, whether it is the root or below it) the id is
/// `<chunk>/<stem>`. Elsewhere a DeepCAD stem (eight digits) takes the chunk
/// its first four digits name, and any other stem stands alone. The
/// held-out split hashes this id, so it must not depend on how the corpus
/// path was given.
#[must_use]
pub fn canonical_id(chunk: Option<&str>, stem: &str) -> String {
    match chunk.filter(|c| is_chunk(c)) {
        Some(chunk) => format!("{chunk}/{stem}"),
        None if is_deepcad_stem(stem) => format!("{}/{stem}", &stem[..4]),
        None => stem.to_owned(),
    }
}

/// Every `*.json` case under `root`: `root/<chunk>/<id>.json` (DeepCAD's
/// layout) and `root/<id>.json`, sorted by canonical id. `root` may be a
/// whole corpus or one chunk directory; ids are the same either way.
///
/// # Errors
///
/// When a directory cannot be read or two files have the same canonical id.
pub fn list(root: &Path) -> Result<Vec<CaseFile>, String> {
    let fail = |e: std::io::Error| format!("{}: {e}", root.display());
    let mut cases = Vec::new();
    collect_cases(root, None, &mut cases).map_err(fail)?;
    for entry in std::fs::read_dir(root).map_err(fail)? {
        let entry = entry.map_err(fail)?;
        let path = entry.path();
        if path.is_dir() {
            let name = entry.file_name();
            collect_cases(&path, Some(&name.to_string_lossy()), &mut cases).map_err(fail)?;
        }
    }
    cases.sort_by(|a, b| a.id.cmp(&b.id));
    for pair in cases.windows(2) {
        let (a, b) = (&pair[0], &pair[1]);
        if a.id == b.id {
            return Err(format!(
                "duplicate case id {} in {} and {}",
                a.id,
                a.path.display(),
                b.path.display()
            ));
        }
    }
    Ok(cases)
}

/// `count` cases of `split` drawn without replacement by `seed` (all of
/// them when `count` is `None` or larger), returned sorted by id.
#[must_use]
pub fn select(cases: &[CaseFile], split: Split, count: Option<usize>, seed: u64) -> Vec<CaseFile> {
    let mut pool: Vec<CaseFile> = cases
        .iter()
        .filter(|c| split.holds(&c.id))
        .cloned()
        .collect();
    if let Some(n) = count
        && n < pool.len()
    {
        let mut rng = SplitMix64::keyed(seed, "lupabench/select");
        for i in 0..n {
            let j = i + rng.index(pool.len() - i);
            pool.swap(i, j);
        }
        pool.truncate(n);
        pool.sort_by(|a, b| a.id.cmp(&b.id));
    }
    pool
}

/// Where DeepCAD publishes its data (`cad_json` inside `data.tar`).
pub const DEEPCAD_URL: &str = "https://www.cs.columbia.edu/cg/deepcad/data.tar";

/// The ABC STEP chunk list.
pub const ABC_STEP_LIST_URL: &str = "https://deep-geometry.github.io/abc-dataset/data/step_v00.txt";

fn run(command: &mut Command) -> Result<(), String> {
    let status = command
        .status()
        .map_err(|e| format!("{}: {e}", command.get_program().display()))?;
    if status.success() {
        Ok(())
    } else {
        Err(format!(
            "{} failed: {status}",
            command.get_program().display()
        ))
    }
}

// A private, exclusive staging directory doubles as the fetch lock. Never
// resume a partial transfer or follow an existing staging path.
struct FetchStage(PathBuf);

impl Drop for FetchStage {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn sha256(path: &Path) -> Result<String, String> {
    let file = std::fs::File::open(path).map_err(|e| e.to_string())?;
    let output = Command::new("shasum")
        .args(["-a", "256"])
        .stdin(file)
        .output()
        .map_err(|e| format!("shasum: {e}"))?;
    if !output.status.success() {
        return Err("shasum failed".to_owned());
    }
    let text = String::from_utf8(output.stdout).map_err(|e| e.to_string())?;
    let digest = text.split_whitespace().next().unwrap_or("");
    validate_digest(digest)?;
    Ok(digest.to_ascii_lowercase())
}

fn validate_digest(digest: &str) -> Result<(), String> {
    if digest.len() != 64 || !digest.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("DeepCAD SHA-256 must contain exactly 64 hex digits".to_owned());
    }
    Ok(())
}

/// Download DeepCAD over authenticated HTTPS, then unpack into `cache/deepcad`.
/// Legacy HTTP archives and extracted trees are never trusted. A complete
/// HTTPS download and its SHA-256 receipt are cached in `https-v1`; cached
/// bytes are verified and freshly extracted, so offline operation is safe
/// against interrupted downloads and accidental cache corruption. The cache
/// directory and receipt must be writable only by trusted users.
///
/// Set `LUPABENCH_DEEPCAD_SHA256` to an independently trusted expected digest
/// to additionally pin content (including against origin changes). No
/// authoritative upstream digest is currently bundled.
///
/// # Errors
///
/// On transport, integrity, extraction or tool failures. A leftover
/// `.fetch-in-progress` directory after a killed process must be removed
/// after confirming that no fetch is running; it is never reused.
pub fn fetch_deepcad(cache: &Path) -> Result<PathBuf, String> {
    let expected = std::env::var("LUPABENCH_DEEPCAD_SHA256")
        .map(Some)
        .or_else(|e| match e {
            std::env::VarError::NotPresent => Ok(None),
            std::env::VarError::NotUnicode(_) => Err("invalid DeepCAD SHA-256".to_owned()),
        })?;
    if let Some(digest) = &expected {
        validate_digest(digest)?;
    }
    fetch_deepcad_inner(cache, expected.as_deref())
}

fn fetch_deepcad_inner(cache: &Path, expected: Option<&str>) -> Result<PathBuf, String> {
    let io = |e: std::io::Error| e.to_string();
    let dir = cache.join("deepcad");
    std::fs::create_dir_all(&dir).map_err(io)?;
    #[cfg_attr(not(unix), allow(unused_mut))]
    let mut builder = std::fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    let staging = dir.join(".fetch-in-progress");
    builder
        .create(&staging)
        .map_err(|e| format!("{}: {e}", staging.display()))?;
    let stage = FetchStage(staging);
    let archive = stage.0.join("data.tar");
    let authenticated = dir.join("https-v1");
    let cached = authenticated.join("data.tar");
    let receipt = authenticated.join("data.sha256");
    // The receipt is provenance in a trusted local cache, not an upstream
    // signature. Pre-fix archives have no such provenance and are ignored.
    let previous = match std::fs::read_to_string(&receipt) {
        Ok(text) => {
            validate_digest(&text)?;
            Some(text)
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(io(e)),
    };
    if let Some(digest) = &previous {
        let meta = std::fs::symlink_metadata(&cached).map_err(io)?;
        if !meta.file_type().is_file() {
            return Err("DeepCAD cached archive is not a regular file".to_owned());
        }
        std::fs::copy(&cached, &archive).map_err(io)?;
        if sha256(&archive)? != digest.to_ascii_lowercase() {
            return Err("DeepCAD cached archive SHA-256 mismatch".to_owned());
        }
    } else {
        let output = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&archive)
            .map_err(io)?;
        run(Command::new("curl")
            // --disable must be first: a curlrc must not disable TLS checks.
            .args([
                "--disable",
                "--fail",
                "--location",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--retry",
                "3",
                "--url",
                DEEPCAD_URL,
            ])
            .stdout(output))?;
    }
    let digest = sha256(&archive)?;
    if let Some(expected) = expected
        && !digest.eq_ignore_ascii_case(expected)
    {
        return Err("DeepCAD archive does not match trusted expected SHA-256".to_owned());
    }
    // No tar process runs until transport and integrity verification finish.
    run(Command::new("tar")
        .env_remove("TAR_OPTIONS")
        .arg("-xf")
        .arg(&archive)
        .arg("-C")
        .arg(&stage.0)
        .args(["data/cad_json.tar.gz", "data/train_val_test_split.json"]))?;
    run(Command::new("tar")
        .env_remove("TAR_OPTIONS")
        .arg("-xzf")
        .arg(stage.0.join("data/cad_json.tar.gz"))
        .arg("-C")
        .arg(stage.0.join("data")))?;
    if !stage.0.join("data/cad_json").is_dir() {
        return Err("DeepCAD archive did not contain cad_json".to_owned());
    }
    if previous.is_none() {
        std::fs::create_dir_all(&authenticated).map_err(io)?;
        std::fs::write(stage.0.join("data.sha256"), &digest).map_err(io)?;
        std::fs::rename(&archive, &cached).map_err(io)?;
        std::fs::rename(stage.0.join("data.sha256"), &receipt).map_err(io)?;
    }
    // Replace the extracted tree only after both tar invocations succeed.
    // Old/partially extracted data can never short-circuit verification.
    let data = dir.join("data");
    let old = stage.0.join("old-data");
    match std::fs::rename(&data, &old) {
        Ok(()) => (),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Err(e) => return Err(io(e)),
    }
    if let Err(e) = std::fs::rename(stage.0.join("data"), &data) {
        let _ = std::fs::rename(&old, &data);
        return Err(io(e));
    }
    Ok(data.join("cad_json"))
}

/// Download ABC STEP chunk `chunk` (`0000` to `0099`) into `cache/abc` and
/// unpack it with `7z`, returning the directory. Each chunk is several GB:
/// the caller checks free space first.
///
/// # Errors
///
/// When the chunk is not listed, the archive host fails, or `7z` is missing.
pub fn fetch_abc_step_chunk(cache: &Path, chunk: &str) -> Result<PathBuf, String> {
    let dir = cache.join("abc").join("step");
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let list = dir.join("step_v00.txt");
    if !list.is_file() {
        run(Command::new("curl")
            .args(["-fL", "--retry", "3", "-o"])
            .arg(&list)
            .arg(ABC_STEP_LIST_URL))?;
    }
    let text = std::fs::read_to_string(&list).map_err(|e| format!("{}: {e}", list.display()))?;
    let name = format!("abc_{chunk}_step_v00.7z");
    let url = text
        .lines()
        .find_map(|line| {
            let (url, file) = line.split_once(' ')?;
            (file.trim() == name).then(|| url.to_owned())
        })
        .ok_or_else(|| format!("{name} is not in the ABC chunk list"))?;
    let archive = dir.join(&name);
    if !archive.is_file() {
        run(Command::new("curl")
            .args(["-fL", "--retry", "3", "-o"])
            .arg(&archive)
            .arg(&url))?;
    }
    let out = dir.join(chunk);
    if !out.is_dir() {
        run(Command::new("7z")
            .arg("x")
            .arg(format!("-o{}", out.display()))
            .arg(&archive))?;
    }
    Ok(out)
}

/// The reference STEP files of a DeepCAD case `id` (`<chunk>/<8-digit id>`)
/// under an ABC STEP directory: `abc/<id8>/*.step`,
/// `abc/<chunk>/<id8>/*.step` or `abc/<id8>*.step`, sorted.
#[must_use]
pub fn abc_step_files(abc: &Path, id: &str) -> Vec<PathBuf> {
    let (chunk, stem) = id.rsplit_once('/').unwrap_or(("", id));
    let mut found = Vec::new();
    for dir in [abc.join(stem), abc.join(chunk).join(stem)] {
        if let Ok(entries) = std::fs::read_dir(&dir) {
            found.extend(
                entries
                    .filter_map(Result::ok)
                    .map(|e| e.path())
                    .filter(|p| {
                        p.extension().and_then(|e| e.to_str()).is_some_and(|e| {
                            e.eq_ignore_ascii_case("step") || e.eq_ignore_ascii_case("stp")
                        })
                    }),
            );
        }
        if !found.is_empty() {
            break;
        }
    }
    if found.is_empty()
        && let Ok(entries) = std::fs::read_dir(abc)
    {
        found.extend(
            entries
                .filter_map(Result::ok)
                .map(|e| e.path())
                .filter(|p| {
                    p.file_name().and_then(|n| n.to_str()).is_some_and(|n| {
                        n.starts_with(stem) && n.to_ascii_lowercase().ends_with(".step")
                    })
                }),
        );
    }
    found.sort();
    found
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used)]

    use super::*;

    #[test]
    fn holdout_is_a_stable_tenth() {
        let ids: Vec<String> = (0..20_000)
            .map(|i| format!("{:04}/{i:08}", i / 10_000))
            .collect();
        let held = ids.iter().filter(|id| is_holdout(id)).count();
        assert!((1_800..2_200).contains(&held), "{held}");
        // Pinned: the split never moves.
        assert_eq!(
            ids.iter().take(200).filter(|id| is_holdout(id)).count(),
            ids.iter()
                .take(200)
                .filter(|id| fnv1a(&format!("lupabench/holdout/v1/{id}")).is_multiple_of(10))
                .count()
        );
    }

    #[test]
    fn selection_is_deterministic_and_split_pure() {
        let cases: Vec<CaseFile> = (0..1000)
            .map(|i| CaseFile {
                id: format!("0000/{i:08}"),
                path: PathBuf::from(format!("{i}.json")),
            })
            .collect();
        let a = select(&cases, Split::Dev, Some(50), 1);
        let b = select(&cases, Split::Dev, Some(50), 1);
        let c = select(&cases, Split::Dev, Some(50), 2);
        assert_eq!(a, b);
        assert_ne!(a, c);
        assert_eq!(a.len(), 50);
        assert!(a.iter().all(|x| !is_holdout(&x.id)));
        assert!(a.windows(2).all(|w| w[0].id < w[1].id));
    }

    #[test]
    fn ids_are_canonical_however_the_corpus_is_given() {
        assert_eq!(canonical_id(Some("0000"), "00000009"), "0000/00000009");
        assert_eq!(canonical_id(None, "00000009"), "0000/00000009");
        assert_eq!(canonical_id(Some("0042"), "00420017"), "0042/00420017");
        assert_eq!(canonical_id(Some("0003"), "box"), "0003/box");
        assert_eq!(canonical_id(Some("synthetic"), "box"), "box");
        assert_eq!(canonical_id(None, "box"), "box");

        let root =
            std::env::temp_dir().join(format!("lupabench-corpus-ids-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let chunk = root.join("0000");
        std::fs::create_dir_all(&chunk).unwrap();
        // Find a held-out DeepCAD id, so the split's verdict is tested too.
        let held = (0..1000)
            .map(|i| format!("{i:08}"))
            .find(|stem| is_holdout(&format!("0000/{stem}")))
            .unwrap();
        std::fs::write(chunk.join(format!("{held}.json")), "{}").unwrap();
        let whole = list(&root).unwrap();
        let one = list(&chunk).unwrap();
        let _ = std::fs::remove_dir_all(&root);
        assert_eq!(whole.len(), 1);
        assert_eq!(whole[0].id, format!("0000/{held}"));
        assert_eq!(one[0].id, whole[0].id);
        assert!(Split::Holdout.holds(&one[0].id));
        assert!(!Split::Dev.holds(&one[0].id));
    }
}
