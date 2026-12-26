//! One item copied: packed beside its final name, read back whole, compared, then renamed.

use std::fs::{self, DirBuilder, File, FileTimes, OpenOptions};
use std::io::{self, BufWriter, Read, Write};
use std::os::unix::fs::{DirBuilderExt as _, OpenOptionsExt as _};
use std::path::{Path, PathBuf};
use std::time::{Duration, UNIX_EPOCH};

use ct_sys::digest::{Algorithm, Digest, hex_of};
use ct_sys::exits::Failure;
use ct_sys::time;
use flate2::read::MultiGzDecoder;
use flate2::write::GzEncoder;
use flate2::{Compression, GzBuilder};

use super::{files_under, tar};

/// What a copy is called until it is whole.
const PARTIAL: &str = ".partial";
const CHUNK: usize = 1 << 20;
/// "Unknown", as the system a gzip file was made on.
const ANY_SYSTEM: u8 = 255;

/// A stream that takes the digest of what passes through it.
struct Hashed<S> {
    stream: S,
    digest: Digest,
}

impl<S> Hashed<S> {
    fn new(stream: S) -> Self {
        Hashed {
            stream,
            digest: Digest::new(Algorithm::Sha256),
        }
    }
}

impl<S: Write> Write for Hashed<S> {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        let count = self.stream.write(bytes)?;
        self.digest.update(bytes.get(..count).unwrap_or(bytes));
        Ok(count)
    }

    fn flush(&mut self) -> io::Result<()> {
        self.stream.flush()
    }
}

type Packed = Hashed<GzEncoder<BufWriter<File>>>;

/// Begins a gzip file, which names itself where the format can hold its name (Latin-1).
fn pack(path: &Path) -> io::Result<Packed> {
    let name = path.file_name().unwrap_or_default().to_str();
    let latin: Option<Vec<u8>> =
        name.and_then(|name| name.chars().map(|c| u8::try_from(c).ok()).collect());
    let mut header = GzBuilder::new()
        .mtime(u32::try_from(time::seconds_now()).unwrap_or(0))
        .operating_system(ANY_SYSTEM);
    if let Some(name) = latin.filter(|name| !name.is_empty()) {
        header = header.filename(name);
    }
    // Its owner's alone from the first byte, and new: a run that was killed may have left one, with
    // whatever mode.
    if let Err(error) = fs::remove_file(path)
        && error.kind() != io::ErrorKind::NotFound
    {
        return Err(error);
    }
    let file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(path)?;
    let file = BufWriter::with_capacity(CHUNK, file);
    Ok(Hashed::new(header.write(file, Compression::best())))
}

/// Ends it and puts it on the disk; the digest of what went into it.
fn finish(packed: Packed) -> io::Result<String> {
    let file = packed.stream.finish()?;
    let file = file.into_inner().map_err(io::IntoInnerError::into_error)?;
    file.sync_all()?;
    Ok(packed.digest.hex())
}

/// Makes a copy with `write`, which gives the digest of what it packed, and keeps it under its name
/// once it reads back the same.
fn keep(
    target: &Path,
    written: i64,
    write: impl FnOnce(&Path) -> Result<String, Failure>,
) -> Result<(), Failure> {
    let failed = |path: &Path, error| Failure::file(path, error);
    if let Some(directory) = target.parent() {
        make_directories(directory)?;
    }
    let mut beside = target.as_os_str().to_owned();
    beside.push(PARTIAL);
    let beside = PathBuf::from(beside);
    let done = (|| {
        let digest = write(&beside)?;
        let back = File::open(&beside).map_err(|error| failed(&beside, error))?;
        let back = hex_of(
            Algorithm::Sha256,
            MultiGzDecoder::new(io::BufReader::with_capacity(CHUNK, back)),
        );
        if back.map_err(|error| failed(&beside, error))? != digest {
            return Err(Failure::File {
                path: None,
                error: io::Error::other(format!(
                    "{}: does not read back as written",
                    target.display()
                )),
            });
        }
        let at = UNIX_EPOCH + Duration::from_secs(u64::try_from(written).unwrap_or(0));
        let times = FileTimes::new().set_accessed(at).set_modified(at);
        File::open(&beside)
            .and_then(|copy| copy.set_times(times))
            .map_err(|error| failed(&beside, error))?;
        fs::rename(&beside, target).map_err(|error| failed(&beside, error))
    })();
    if done.is_err() {
        // A half copy is nobody's; what kept it from being whole is what counts.
        drop(fs::remove_file(&beside));
    }
    done
}

/// Makes a copy's directory, which nobody else may enter, and those above it.
fn make_directories(directory: &Path) -> Result<(), Failure> {
    if directory.is_dir() {
        return Ok(());
    }
    let failed = |error| Failure::file(directory, error);
    if let Some(above) = directory.parent() {
        fs::create_dir_all(above).map_err(failed)?;
    }
    match DirBuilder::new().mode(0o700).create(directory) {
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists && directory.is_dir() => Ok(()),
        made => made.map_err(failed),
    }
}

/// Keeps a file packed by itself, with the time it was last written.
pub(super) fn keep_file(source: &Path, target: &Path) -> Result<(), Failure> {
    use std::os::unix::fs::MetadataExt as _;
    let failed = |error| Failure::file(source, error);
    // Before it is read: one appended to meanwhile is newer than its copy, and is kept again.
    let written = fs::metadata(source).map_err(failed)?.mtime();
    keep(target, written, |beside| {
        let mut file = File::open(source).map_err(failed)?;
        let theirs = |error| Failure::file(beside, error);
        let mut packed = pack(beside).map_err(theirs)?;
        copy(&mut file, &mut packed, source, beside)?;
        finish(packed).map_err(theirs)
    })
}

/// Copies to the end, an error named by the side it was on.
fn copy(
    from: &mut impl Read,
    to: &mut impl Write,
    source: &Path,
    target: &Path,
) -> Result<u64, Failure> {
    let (mut buffer, mut total) = (vec![0; CHUNK], 0);
    loop {
        match from.read(&mut buffer) {
            Ok(0) => return Ok(total),
            Ok(count) => {
                let bytes = buffer.get(..count).unwrap_or_default();
                to.write_all(bytes)
                    .map_err(|error| Failure::file(target, error))?;
                total += u64::try_from(count).unwrap_or(0);
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(error) => return Err(Failure::file(source, error)),
        }
    }
}

/// Keeps a directory as one archive, every file in it compared.
pub(super) fn keep_tree(source: &Path, target: &Path, last: i64) -> Result<(), Failure> {
    let files = files_under(source)?;
    let base = source.file_name().unwrap_or_default();
    keep(target, last, |beside| {
        let theirs = |error| Failure::file(beside, error);
        let mut packed = pack(beside).map_err(theirs)?;
        let mut archive = tar::Tar::new(&mut packed);
        let mut digests = Vec::new();
        for (path, _) in &files {
            let name = Path::new(base).join(path.strip_prefix(source).unwrap_or(path));
            digests.push(archive.add(path, &name, beside)?);
        }
        archive.finish().map_err(theirs)?;
        // The sources again: one written to since it was read is not what was kept.
        for ((path, _), digest) in files.iter().zip(digests) {
            let now = File::open(path).and_then(|file| hex_of(Algorithm::Sha256, file));
            if now.map_err(|error| Failure::file(path, error))? != digest {
                return Err(Failure::File {
                    path: None,
                    error: io::Error::other(format!(
                        "{}: does not read back as written",
                        target.display()
                    )),
                });
            }
        }
        finish(packed).map_err(theirs)
    })
}
