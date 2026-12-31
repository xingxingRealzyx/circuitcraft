#![cfg_attr(all(windows, not(test)), windows_subsystem = "windows")]

#[cfg(windows)]
mod desktop;
#[cfg(any(test, windows))]
mod host;

#[cfg(windows)]
fn main() {
    if let Err(e) = desktop::start() {
        if std::env::args_os().len() == 1 {
            rfd::MessageDialog::new()
                .set_title("CircuitCraft")
                .set_description(e.to_string())
                .set_level(rfd::MessageLevel::Error)
                .show();
        }
        eprintln!("{e}");
        std::process::exit(2);
    }
}

#[cfg(not(windows))]
fn main() {
    eprintln!("This application requires Windows.");
    std::process::exit(2);
}
