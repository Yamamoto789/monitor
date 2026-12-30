//! Atomic replacement and BSD flock interoperate with Python readers and jobs.
use anyhow::{Context, Result, ensure};
use fs2::FileExt;
use serde_json::Value;
use std::{
    fs::{self, File, OpenOptions},
    io::{ErrorKind, Write},
    path::Path,
};

pub fn read_json(path: &Path) -> Result<Value> {
    Ok(serde_json::from_slice(&fs::read(path)?)?)
}

pub fn read_optional(path: &Path) -> Result<Option<Value>> {
    match fs::read(path) {
        Ok(data) => Ok(Some(serde_json::from_slice(&data)?)),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}

pub fn atomic(path: &Path, data: &Value) -> Result<()> {
    let parent = path.parent().context("No parent directory")?;
    fs::create_dir_all(parent)?;
    ensure!(!path.is_symlink(), "Cannot replace symbolic link");
    let mut file = tempfile::NamedTempFile::new_in(parent)?;
    serde_json::to_writer(&mut file, data)?;
    file.write_all(b"\n")?;
    file.as_file().sync_all()?;
    file.persist(path)?;
    Ok(())
}

pub fn private_file(path: &Path) -> Result<File> {
    fs::create_dir_all(path.parent().context("Missing directory")?)?;
    ensure!(!path.is_symlink(), "Refusing symbolic link");
    let mut options = OpenOptions::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    Ok(options.create(true).append(true).open(path)?)
}

// Do not unlink a lock file. A different process may already be waiting on its inode.
pub fn lock(path: &Path, blocking: bool) -> Result<Option<File>> {
    let file = private_file(path)?;
    if blocking {
        FileExt::lock_exclusive(&file)?;
    } else if let Err(error) = FileExt::try_lock_exclusive(&file) {
        if error.kind() == ErrorKind::WouldBlock {
            return Ok(None);
        }
        return Err(error.into());
    }
    Ok(Some(file))
}
