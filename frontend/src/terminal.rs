//! Opens a terminal running `ssh <user>@<address> -p <port>`. The password is typed there, not stored.

use std::env;
use std::process::Command;

#[cfg(unix)]
fn on_path(bin: &str) -> bool {
    env::var_os("PATH")
        .map(|paths| env::split_paths(&paths).any(|dir| dir.join(bin).is_file()))
        .unwrap_or(false)
}

/// Linux terminal emulators, tried in order. macOS comes later.
#[cfg(unix)]
const LAUNCHERS: [&str; 4] = ["gnome-terminal", "konsole", "xfce4-terminal", "xterm"];

#[cfg(unix)]
fn args_for(bin: &str, ssh_command: &[String]) -> Vec<String> {
    match bin {
        // xfce4-terminal takes one command string instead of an argument list
        "xfce4-terminal" => vec!["-e".into(), ssh_command.join(" ")],
        "gnome-terminal" => std::iter::once("--".to_string()).chain(ssh_command.iter().cloned()).collect(),
        _ => std::iter::once("-e".to_string()).chain(ssh_command.iter().cloned()).collect(),
    }
}

#[cfg(unix)]
pub fn open_ssh(user: &str, address: &str, port: u16) -> Result<String, String> {
    let ssh_command: Vec<String> = vec![
        "ssh".into(),
        "-p".into(),
        port.to_string(),
        format!("{user}@{address}"),
    ];
    for bin in LAUNCHERS {
        if on_path(bin) {
            Command::new(bin)
                .args(args_for(bin, &ssh_command))
                .spawn()
                .map_err(|e| e.to_string())?;
            return Ok(format!("Opened SSH in {bin}"));
        }
    }
    Err(format!("No terminal emulator found (tried {})", LAUNCHERS.join(", ")))
}

/// Windows: Windows Terminal if it is installed, otherwise a classic console window.
/// Not tested on Windows yet.
#[cfg(windows)]
pub fn open_ssh(user: &str, address: &str, port: u16) -> Result<String, String> {
    let ssh = format!("ssh -p {port} {user}@{address}");
    let result = if on_path("wt.exe") {
        Command::new("wt").args(["cmd", "/k", &ssh]).spawn().map(|_| "Opened SSH in Windows Terminal")
    } else {
        Command::new("cmd")
            .args(["/C", "start", "", "cmd", "/K", &ssh])
            .spawn()
            .map(|_| "Opened SSH in a console window")
    };
    result.map(str::to_string).map_err(|e| e.to_string())
}

#[cfg(windows)]
fn on_path(bin: &str) -> bool {
    env::var_os("PATH")
        .map(|paths| env::split_paths(&paths).any(|dir| dir.join(bin).is_file()))
        .unwrap_or(false)
}

/// Other systems: nothing to launch yet.
#[cfg(not(any(unix, windows)))]
pub fn open_ssh(_user: &str, _address: &str, _port: u16) -> Result<String, String> {
    Err("No terminal launcher for this system yet.".into())
}
