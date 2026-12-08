use std::io;
use std::path::PathBuf;
use std::process::{Command, ExitCode};

fn launch() -> io::Result<ExitCode> {
    let mut args = std::env::args_os().skip(1);
    let engine = args
        .next()
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "missing engine resource path"))?;
    let python = engine.join("python");
    let app = engine.join("app");
    #[cfg(windows)]
    let executable = python.join("python.exe");
    #[cfg(not(windows))]
    let executable = python.join("bin/python3.13");
    let entrypoint = app.join("run.py");
    if args.next().is_some() || !executable.is_file() || !entrypoint.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "embedded Python engine is incomplete",
        ));
    }
    let mut command = Command::new(executable);
    command
        .arg("-u")
        .arg("-s")
        .arg("-B")
        .arg(entrypoint)
        .current_dir(app)
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH");
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        Err(command.exec())
    }
    #[cfg(not(unix))]
    {
        Ok(
            if command.status()?.success() {
                ExitCode::SUCCESS
            } else {
                ExitCode::FAILURE
            },
        )
    }
}

fn main() -> ExitCode {
    match launch() {
        Ok(code) => code,
        Err(err) => {
            eprintln!("Embedded Human Agent engine could not start: {err}");
            ExitCode::FAILURE
        }
    }
}
