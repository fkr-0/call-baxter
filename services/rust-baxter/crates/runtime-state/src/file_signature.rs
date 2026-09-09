/// Pure representation of the Python reload loop's `(st_ino, st_mtime_ns, st_size)` signature.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FileSignature {
    pub inode: u64,
    pub mtime_ns: i128,
    pub size: u64,
}

impl FileSignature {
    pub const fn new(inode: u64, mtime_ns: i128, size: u64) -> Self {
        Self {
            inode,
            mtime_ns,
            size,
        }
    }
}

/// Classification only. It performs no filesystem I/O and never triggers a reload itself.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConfigFileChange {
    /// Both observations are present and byte-for-byte identical, or both are missing.
    Unchanged { signature: Option<FileSignature> },
    /// A previously missing configuration is present again and may be prepared for reload.
    Appeared { current: FileSignature },
    /// At least one inode/mtime-ns/size field changed and the new file may be prepared for reload.
    Changed {
        previous: FileSignature,
        current: FileSignature,
    },
    /// The active configuration disappeared. The published runtime must remain untouched.
    Disappeared { previous: FileSignature },
}

/// Classify two file observations using exactly inode, nanosecond mtime, and size semantics.
pub const fn classify_config_file_change(
    previous: Option<FileSignature>,
    current: Option<FileSignature>,
) -> ConfigFileChange {
    match (previous, current) {
        (None, None) => ConfigFileChange::Unchanged { signature: None },
        (None, Some(current)) => ConfigFileChange::Appeared { current },
        (Some(previous), None) => ConfigFileChange::Disappeared { previous },
        (Some(previous), Some(current)) if signatures_equal(previous, current) => {
            ConfigFileChange::Unchanged {
                signature: Some(current),
            }
        }
        (Some(previous), Some(current)) => ConfigFileChange::Changed { previous, current },
    }
}

const fn signatures_equal(left: FileSignature, right: FileSignature) -> bool {
    left.inode == right.inode && left.mtime_ns == right.mtime_ns && left.size == right.size
}
