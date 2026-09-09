use std::path::PathBuf;

use rust_baxter_parity::{default_fixture_directory, verify};

fn main() {
    if let Err(message) = run() {
        eprintln!("rust-baxter-parity: {message}");
        std::process::exit(2);
    }
}

fn run() -> Result<(), String> {
    let mut fixtures = default_fixture_directory();
    let mut database: Option<PathBuf> = None;
    let mut action_refs = Vec::new();
    let mut args = std::env::args().skip(1);
    while let Some(argument) = args.next() {
        match argument.as_str() {
            "--fixtures" => {
                fixtures = PathBuf::from(args.next().ok_or("--fixtures requires a path")?);
            }
            "--database" => {
                database = Some(PathBuf::from(
                    args.next().ok_or("--database requires a path")?,
                ));
            }
            "--action-ref" => {
                action_refs.push(args.next().ok_or("--action-ref requires a reference")?);
            }
            "-h" | "--help" => {
                println!(
                    "usage: rust-baxter-parity [--fixtures DIR] [--database EXISTING.sqlite3] [--action-ref REF ...]\n\nEmits deterministic JSON. Never creates, migrates, repairs, or writes a database."
                );
                return Ok(());
            }
            _ => return Err(format!("unknown argument: {argument}")),
        }
    }

    let report =
        verify(&fixtures, database.as_deref(), &action_refs).map_err(|error| error.to_string())?;
    let bytes = report
        .to_deterministic_json()
        .map_err(|error| error.to_string())?;
    print!("{}", String::from_utf8_lossy(&bytes));
    Ok(())
}
