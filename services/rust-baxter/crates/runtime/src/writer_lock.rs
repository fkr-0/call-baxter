use fs2::FileExt;
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::{Result, RuntimeError};

pub fn scheduler_writer_lock_path(database_path: &Path) -> Result<PathBuf> {
    let file_name = database_path
        .file_name()
        .ok_or_else(|| RuntimeError::InvalidDatabasePath(database_path.to_path_buf()))?;
    let mut lock_name = file_name.to_os_string();
    lock_name.push(".scheduler-writer.lock");
    Ok(database_path.with_file_name(lock_name))
}

/// Process-lifetime scheduler writer fence shared with Python `ScheduleManager`.
///
/// The lock is an OS advisory exclusive lock. Rust keeps it for the entire daemon lifetime; Python
/// takes the same lock around each reconciliation or complete due-run window. Crash cleanup is
/// therefore handled by the kernel rather than by a stale timestamp lease.
pub struct SchedulerWriterGuard {
    path: PathBuf,
    file: File,
}

impl SchedulerWriterGuard {
    pub fn acquire(database_path: &Path) -> Result<Self> {
        let path = scheduler_writer_lock_path(database_path)?;
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(&path)?;
        FileExt::try_lock_exclusive(&file)
            .map_err(|_| RuntimeError::SchedulerWriterConflict(path.clone()))?;

        file.set_len(0)?;
        writeln!(
            file,
            "writer=rust pid={} acquired_unix_ms={}",
            std::process::id(),
            chrono::Utc::now().timestamp_millis()
        )?;
        file.flush()?;

        Ok(Self { path, file })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for SchedulerWriterGuard {
    fn drop(&mut self) {
        let _ = FileExt::unlock(&self.file);
    }
}
