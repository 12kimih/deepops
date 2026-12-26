//! What the host's packages and deepops' staged installs own: the one reading of dpkg, rpm, ucf
//! and the staged installs' manifests.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::ffi::OsString;
use std::fs;
use std::io::{self, Read};
use std::os::unix::ffi::{OsStrExt as _, OsStringExt as _};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;
use std::time::Duration;

use ct_sys::digest::{self, Algorithm};
use ct_sys::exits::Failure;
use ct_sys::proc::{Call, Error, Raw};
use ct_text::Json;
use ct_text::json;
use ct_text::text::{lines, partition, strip, words};
use md5::{Digest as _, Md5};

use super::{ends_with, listed};

/// dpkg's per-package files (PACKAGE.list, its scripts).
pub(crate) const DPKG_INFO: &str = "/var/lib/dpkg/info";
const UCF_REGISTRY: &str = "/var/lib/ucf/registry";
const UCF_HASHFILE: &str = "/var/lib/ucf/hashfile";
/// How long a query of a whole database may take: a held lock or a hung network path must end
/// the run with an error, not hold it for ever.
const QUERY_TIMEOUT: Duration = Duration::from_mins(15);
/// rpm's line per file of every installed package: its flags ("c" a configuration file), the
/// digest it ships ("" for a directory or a ghost) and the path, which may hold spaces.
const RPM_FILES: &str = "[%{FILEFLAGS:fflags} %{FILEDIGESTS} %{FILENAMES}\n]";

/// Merged /usr: /lib, /bin and /sbin are links into /usr, and dpkg lists a file under whichever
/// name its package was built with. Every path is compared spelled one way, or an installed
/// kernel's modules read as nobody's.
static MERGED: LazyLock<Vec<String>> = LazyLock::new(|| {
    ["bin", "sbin", "lib", "lib32", "lib64", "libx32"]
        .map(|name| format!("/{name}"))
        .into_iter()
        .filter(|path| Path::new(path).is_symlink())
        .collect()
});

/// The path with a merged-/usr alias spelled through /usr (/lib/x is /usr/lib/x).
pub(crate) fn canonical(path: &Path) -> PathBuf {
    if MERGED.iter().any(|alias| path.starts_with(alias)) {
        let mut whole = OsString::from("/usr");
        whole.push(path);
        return whole.into();
    }
    path.to_owned()
}

pub(crate) fn has_dpkg() -> bool {
    Path::new(DPKG_INFO).is_dir()
}

/// Which exit statuses are an answer.
#[derive(Debug, Clone, Copy)]
pub(super) enum Statuses {
    /// These alone.
    Of(&'static [i32]),
    /// Any: a command that verifies exits with what it found.
    Any,
}

/// Why a package database did not answer: never read as "none found".
enum Unread {
    NotInstalled(String),
    Other(String),
}

impl From<Unread> for Failure {
    fn from(error: Unread) -> Self {
        let (Unread::NotInstalled(said) | Unread::Other(said)) = error;
        Failure::NoAnswer(said)
    }
}

/// A command's output, the one way a package database is asked. An error where it cannot start,
/// takes too long, exits with another status, or says `error:` on standard error: rpm with a
/// damaged or locked database does, and may still exit with 0 and nothing said.
fn asked(argv: &[&str], statuses: Statuses) -> Result<Raw, Unread> {
    let program = argv.first().copied().unwrap_or_default();
    let done = Call::new(argv.iter().copied(), QUERY_TIMEOUT).run_raw();
    let done = done.map_err(|error| match error {
        Error::NotFound(own) => Unread::NotInstalled(format!(
            "{program} could not run: [Errno 2] No such file or directory: '{own}'"
        )),
        Error::Timeout(limit) => Unread::Other(format!(
            "{program} did not answer within {} s",
            limit.as_secs()
        )),
        error => Unread::Other(format!("{program} could not run: {error}")),
    })?;
    let said = String::from_utf8_lossy(&done.stderr);
    let said = lines(strip(&said));
    let errors = said
        .iter()
        .copied()
        .filter(|line| line.starts_with("error:"));
    let mut why: Vec<&str> = errors.collect();
    let expected = match statuses {
        Statuses::Of(statuses) => statuses.contains(&done.status),
        Statuses::Any => true,
    };
    if why.is_empty() {
        if expected {
            return Ok(done);
        }
        why = said.into_iter().take(3).collect();
    }
    let why = if why.is_empty() {
        "nothing on standard error".to_owned()
    } else {
        why.join("; ")
    };
    let command: Vec<&str> = argv.iter().take(2).copied().collect();
    let command = command.join(" ");
    Err(Unread::Other(format!(
        "{command} exited {}: {why}",
        done.status
    )))
}

pub(super) fn query(argv: &[&str], statuses: Statuses) -> Result<String, Failure> {
    Ok(asked(argv, statuses)?.text().stdout)
}

/// The lines of a text that are not blank, as bytes: a name in one is any.
fn filled(text: &[u8]) -> impl Iterator<Item = &[u8]> {
    let lines = text.split(|&b| b == b'\n');
    lines.filter(|line| !line.trim_ascii().is_empty())
}

fn bytes_of(path: &Path) -> Result<Vec<u8>, Failure> {
    fs::read(path).map_err(|error| Failure::file(path, error))
}

fn path_of(bytes: &[u8]) -> PathBuf {
    OsString::from_vec(bytes.to_vec()).into()
}

/// Paths something owns, each spelled one way ([`canonical`]).
#[derive(Debug, Clone, Default)]
pub(crate) struct Owned(HashSet<PathBuf>);

impl Owned {
    /// Every path a package owns (dpkg, else rpm), on Debian the configuration files a package's
    /// scripts keep through ucf too. An error when the database does not answer, or answers that
    /// no package owns anything: whoever asks reads the set as "what must stay". Empty only
    /// where neither dpkg nor rpm is.
    pub(crate) fn by_packages() -> Result<Self, Failure> {
        let mut owned = Owned::default();
        if !has_dpkg() {
            let out = match asked(&["rpm", "-qal"], Statuses::Of(&[0])) {
                Err(Unread::NotInstalled(_)) => return Ok(owned),
                out => out?,
            };
            let paths = filled(&out.stdout).filter(|line| line.starts_with(b"/"));
            owned.add(paths.map(path_of));
            if owned.0.is_empty() {
                let said = "rpm -qal named no file: the rpm database is damaged";
                return Err(Failure::NoAnswer(said.to_owned()));
            }
            return Ok(owned);
        }
        for list in listed(Path::new(DPKG_INFO)).unwrap_or_default() {
            if ends_with(&list, ".list") {
                owned.add(filled(&bytes_of(&list)?).map(path_of));
            }
        }
        if owned.0.is_empty() {
            let said =
                format!("{DPKG_INFO} lists no package's files: the dpkg database is damaged");
            return Err(Failure::NoAnswer(said));
        }
        if Path::new(UCF_REGISTRY).is_file() {
            // A line is a package and the file.
            for line in filled(&bytes_of(Path::new(UCF_REGISTRY))?) {
                let mut words = line
                    .split(u8::is_ascii_whitespace)
                    .filter(|word| !word.is_empty());
                if let (Some(_), Some(path)) = (words.next(), words.next_back()) {
                    owned.add([path_of(path)]);
                }
            }
        }
        Ok(owned)
    }

    /// Adds every file and directory a staged install's manifest lists.
    pub(crate) fn with_staged(mut self, manifests: &str) -> Result<Self, Failure> {
        if manifests.is_empty() {
            return Ok(self);
        }
        let own = |path: &PathBuf| {
            ends_with(path, ".json") && !super::name_of(path).as_bytes().starts_with(b".")
        };
        for manifest in listed(Path::new(manifests))
            .unwrap_or_default()
            .iter()
            .filter(|path| own(path))
        {
            let text =
                fs::read_to_string(manifest).map_err(|error| Failure::file(manifest, error))?;
            let data = json::parse(&text)
                .map_err(|error| Failure::NoAnswer(format!("{}: {error}", manifest.display())))?;
            for key in ["files", "dirs"] {
                self.add(
                    data.get(key)
                        .items()
                        .iter()
                        .filter_map(Json::as_str)
                        .map(PathBuf::from),
                );
            }
        }
        Ok(self)
    }

    fn add(&mut self, paths: impl IntoIterator<Item = PathBuf>) {
        self.0
            .extend(paths.into_iter().map(|path| canonical(&path)));
    }

    pub(crate) fn extend(&mut self, paths: &HashSet<PathBuf>) {
        self.0.extend(paths.iter().cloned());
    }

    pub(crate) fn has(&self, path: &Path) -> bool {
        self.0.contains(&canonical(path))
    }

    pub(crate) fn iter(&self) -> impl Iterator<Item = &Path> {
        self.0.iter().map(PathBuf::as_path)
    }
}

/// The digest of every configuration file as its installed package ships it: dpkg's conffiles
/// (one a package no longer ships left out) and the files kept through ucf, md5; where dpkg is
/// not, rpm's, in the package's algorithm. Nothing where neither answers.
pub(crate) fn shipped_digests() -> Result<HashMap<PathBuf, String>, Failure> {
    let mut shipped = HashMap::new();
    let argv = if has_dpkg() {
        ["dpkg-query", "-W", "-f", "${Conffiles}\n"]
    } else {
        ["rpm", "-qa", "--queryformat", RPM_FILES]
    };
    let Ok(done) = Call::new(argv, QUERY_TIMEOUT).run() else {
        return Ok(shipped);
    };
    if !has_dpkg() {
        for line in lines(&done.stdout) {
            let (flags, rest) = partition(line, " ");
            let (digest, path) = partition(rest, " ");
            if flags.contains('c') && !digest.is_empty() && path.starts_with('/') {
                shipped.insert(path.into(), digest.to_owned());
            }
        }
        return Ok(shipped);
    }
    for line in lines(&done.stdout) {
        if let [path, digest] = words(line).as_slice()
            && path.starts_with('/')
        {
            shipped.insert(path.into(), (*digest).to_owned());
        }
    }
    if Path::new(UCF_HASHFILE).is_file() {
        for line in filled(&bytes_of(Path::new(UCF_HASHFILE))?) {
            let line = line.trim_ascii();
            let end = line
                .iter()
                .position(u8::is_ascii_whitespace)
                .unwrap_or(line.len());
            let (digest, path) = line.split_at_checked(end).unwrap_or_default();
            if path.trim_ascii().starts_with(b"/") {
                let digest = String::from_utf8_lossy(digest).into_owned();
                shipped.insert(path_of(path.trim_ascii()), digest);
            }
        }
    }
    Ok(shipped)
}

fn md5_of(mut file: impl Read) -> io::Result<String> {
    let mut md5 = Md5::new();
    let mut buffer = vec![0; 1 << 16];
    loop {
        match file.read(&mut buffer) {
            Ok(0) => break,
            Ok(count) => md5.update(buffer.get(..count).unwrap_or_default()),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(error),
        }
    }
    Ok(hexadecimal(&md5.finalize()))
}

fn hexadecimal(bytes: &[u8]) -> String {
    let digit = |half: u8| char::from_digit(half.into(), 16).unwrap_or_default();
    let digits = bytes
        .iter()
        .flat_map(|byte| [digit(byte >> 4), digit(byte & 0xf)]);
    digits.collect()
}

/// Whether a file is what its package ships: the digest recorded of it, in the algorithm its
/// length names (dpkg's and ucf's md5, rpm's per package); never without one.
pub(crate) fn is_shipped(path: &Path, recorded: Option<&String>) -> io::Result<bool> {
    let Some(recorded) = recorded else {
        return Ok(false);
    };
    let algorithm = match recorded.len() {
        32 => return Ok(md5_of(fs::File::open(path)?)? == *recorded),
        40 => Algorithm::Sha1,
        64 => Algorithm::Sha256,
        128 => Algorithm::Sha512,
        _ => return Ok(false),
    };
    Ok(digest::hex_of(algorithm, fs::File::open(path)?)? == *recorded)
}

/// The packages removed and not purged, their configuration left.
pub(crate) fn removed() -> Result<Vec<String>, Failure> {
    if !has_dpkg() {
        return Ok(Vec::new()); // rpm removes a package's files with it
    }
    let format = "${db:Status-Abbrev} ${binary:Package}\n";
    let out = query(&["dpkg-query", "-W", "-f", format], Statuses::Of(&[0]))?;
    // The status is the line's first three characters: the wanted state, the package's state
    // (c: its configuration alone is left) and the error flag.
    let left = lines(&out)
        .into_iter()
        .filter(|line| line.chars().nth(1) == Some('c'));
    let names = left.filter_map(|line| {
        let (at, _) = line.char_indices().nth(3)?;
        words(line.get(at..)?)
            .first()
            .map(|name| (*name).to_owned())
    });
    let names: BTreeSet<String> = names.collect();
    Ok(names.into_iter().collect())
}
