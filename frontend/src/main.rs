//! INFRASTRUCTURE: a native client for the FastAPI backend (see frontend.md).
//!
//! The UI thread renders state. A background thread (tokio) polls the backend
//! every 4 seconds and runs power, log and settings requests. Results come back
//! to the UI thread through `upgrade_in_event_loop`.

mod api;
mod assets;
mod settings;
mod terminal;
mod update;

use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::OnceLock;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use slint::{Color, Image, Model, ModelRc, VecModel};
use tokio::sync::mpsc;

slint::include_modules!();

const UPDATE_EVERY: Duration = Duration::from_secs(60 * 60);
const POLL_EVERY: Duration = Duration::from_secs(4);
/// Shortest time the refresh spinner turns when the user presses refresh.
const REFRESH_SPIN: Duration = Duration::from_millis(900);

fn green() -> Color {
    Color::from_rgb_u8(0x3d, 0xdc, 0x84)
}
fn red() -> Color {
    Color::from_rgb_u8(0xff, 0x52, 0x52)
}
fn grey() -> Color {
    Color::from_rgb_u8(0x80, 0x80, 0x80)
}
fn light_grey() -> Color {
    Color::from_rgb_u8(0xc0, 0xc0, 0xc0)
}
fn white() -> Color {
    Color::from_rgb_u8(0xff, 0xff, 0xff)
}

/// A start the user asked for and that has not come online yet (UI thread only).
struct Pending {
    since: Instant,
    timeout: Option<Duration>,
    message: Option<String>,
}

thread_local! {
    static PENDING: RefCell<HashMap<String, Pending>> = RefCell::new(HashMap::new());
    /// Last good machine list and when it arrived, for the "data from N min ago" state.
    static LAST: RefCell<Option<(Vec<api::Machine>, Instant)>> = RefCell::new(None);
}

enum Cmd {
    Configure(settings::Settings),
    Refresh,
    Power { id: String, action: String },
    Logs,
    Containers { id: String },
    ContainerAction { id: String, container: String, action: String },
    ContainerLogs { id: String, container: String },
}

enum Event {
    Machines(Result<Vec<api::Machine>, String>),
    Power { id: String, action: String, result: Result<api::PowerReply, String> },
    Logs(Result<Vec<api::LogEntry>, String>),
    /// Newest desktop app release reported by the backend.
    Update(Result<api::AppRelease, String>),
    Notices(Result<Vec<api::Notice>, String>),
    Status(String),
    /// Containers of machine `id`. Ignored when another machine is selected by now.
    Containers { id: String, result: Result<Vec<api::Container>, String> },
    ContainerAction(Result<String, String>),
    ContainerLogs(Result<String, String>),
}

/// When this app was opened, as an ISO 8601 UTC timestamp. The logs page shows only newer entries.
fn started_at() -> &'static str {
    static STARTED: OnceLock<String> = OnceLock::new();
    STARTED.get_or_init(|| iso_utc(SystemTime::now()))
}

fn iso_utc(now: SystemTime) -> String {
    let secs = now.duration_since(UNIX_EPOCH).unwrap_or_default().as_secs() as i64;
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    // Civil date from days since 1970-01-01 (Howard Hinnant's algorithm).
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}+00:00",
        rem / 3600,
        rem % 3600 / 60,
        rem % 60
    )
}

fn main() -> Result<(), slint::PlatformError> {
    let _ = started_at(); // fix the start time before anything else runs
    let ui = AppWindow::new()?;
    ui.set_app_version(env!("CARGO_PKG_VERSION").into()); // one place to bump: Cargo.toml

    let saved = settings::load();
    ui.set_backend_url(saved.backend_url.clone().into());
    ui.set_token(saved.token.clone().into());
    if !saved.is_configured() {
        ui.set_page(2);
        ui.set_status_text("Enter the backend URL and token to connect.".into());
    }

    let (tx, rx) = mpsc::unbounded_channel::<Cmd>();
    spawn_worker(ui.as_weak(), rx, saved.is_configured().then(|| saved.clone()));

    {
        let tx = tx.clone();
        ui.on_refresh(move || {
            let _ = tx.send(Cmd::Refresh);
        });
    }
    {
        let tx = tx.clone();
        ui.on_power(move |id, action| {
            let _ = tx.send(Cmd::Power { id: id.to_string(), action: action.to_string() });
        });
    }
    {
        let tx = tx.clone();
        ui.on_open_logs(move || {
            let _ = tx.send(Cmd::Logs);
        });
    }
    {
        let weak = ui.as_weak();
        ui.on_open_update(move || {
            let Some(ui) = weak.upgrade() else { return };
            if let Err(e) = update::open_url(&ui.get_update_url()) {
                ui.set_status_text(e.into());
            }
        });
    }
    // Docker containers page: the calls run on the worker, for the machine selected in the UI.
    {
        let tx = tx.clone();
        let weak = ui.as_weak();
        ui.on_docker_open(move || {
            let Some(ui) = weak.upgrade() else { return };
            if let Some(id) = selected_id(&ui) {
                ui.set_containers_message("".into());
                ui.set_containers_error("".into());
                ui.set_containers(ModelRc::new(VecModel::from(Vec::<ContainerRow>::new())));
                let _ = tx.send(Cmd::Containers { id });
            }
        });
    }
    {
        let tx = tx.clone();
        let weak = ui.as_weak();
        ui.on_docker_refresh(move || {
            let Some(ui) = weak.upgrade() else { return };
            if let Some(id) = selected_id(&ui) {
                ui.set_containers_message("".into());
                let _ = tx.send(Cmd::Containers { id });
            }
        });
    }
    {
        let tx = tx.clone();
        let weak = ui.as_weak();
        ui.on_docker_action(move |container, action| {
            let Some(ui) = weak.upgrade() else { return };
            if let Some(id) = selected_id(&ui) {
                ui.set_containers_message(format!("{action} requested...").into());
                let _ = tx.send(Cmd::ContainerAction { id, container: container.to_string(), action: action.to_string() });
            }
        });
    }
    {
        let tx = tx.clone();
        let weak = ui.as_weak();
        ui.on_docker_logs(move |container| {
            let Some(ui) = weak.upgrade() else { return };
            if let Some(id) = selected_id(&ui) {
                let _ = tx.send(Cmd::ContainerLogs { id, container: container.to_string() });
            }
        });
    }
    {
        let weak = ui.as_weak();
        ui.on_ssh(move |id| {
            let Some(ui) = weak.upgrade() else { return };
            let found = LAST.with(|l| {
                l.borrow()
                    .as_ref()
                    .and_then(|(list, _)| list.iter().find(|m| m.id == id.as_str()).cloned())
            });
            let Some(machine) = found else {
                ui.set_status_text("Machine not found.".into());
                return;
            };
            let Some(ssh) = machine.ssh.clone() else {
                ui.set_status_text("SSH is not set up for this machine.".into());
                return;
            };
            let Some(address) = machine.tailscale_ip.clone().or(machine.local_ip.clone()) else {
                ui.set_status_text("No IP address to connect to.".into());
                return;
            };
            let message = terminal::open_ssh(&ssh.user, &address, ssh.port).unwrap_or_else(|e| e);
            ui.set_status_text(message.into());
        });
    }
    {
        let weak = ui.as_weak();
        ui.on_copy(move |text| {
            if text.as_str() == "—" {
                return;
            }
            let message = match arboard::Clipboard::new().and_then(|mut c| c.set_text(text.to_string())) {
                Ok(()) => format!("Copied {text}"),
                Err(e) => format!("Copy failed: {e}"),
            };
            if let Some(ui) = weak.upgrade() {
                ui.set_status_text(message.into());
            }
        });
    }
    {
        let weak = ui.as_weak();
        ui.on_save_settings(move |url, token| {
            let Some(ui) = weak.upgrade() else { return };
            let new = settings::Settings {
                backend_url: url.trim().to_string(),
                token: token.trim().to_string(),
            };
            if !new.is_configured() {
                ui.set_status_text("Both the backend URL and the token are needed.".into());
                return;
            }
            match settings::save(&new) {
                Ok(()) => {
                    ui.set_page(0);
                    let _ = tx.send(Cmd::Configure(new));
                }
                Err(e) => ui.set_status_text(format!("Could not save settings: {e}").into()),
            }
        });
    }

    ui.run()
}

/// Background thread: polling, power requests, logs and reconfiguration.
fn spawn_worker(ui: slint::Weak<AppWindow>, mut rx: mpsc::UnboundedReceiver<Cmd>, initial: Option<settings::Settings>) {
    std::thread::spawn(move || {
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .enable_all()
            .build()
            .expect("tokio runtime");
        runtime.block_on(async move {
            let mut client = initial.and_then(|s| api::Client::new(&s.backend_url, &s.token).ok());
            let mut tick = tokio::time::interval(POLL_EVERY);
            let mut update_tick = tokio::time::interval(UPDATE_EVERY);
            loop {
                tokio::select! {
                    _ = update_tick.tick() => {
                        if let Some(c) = client.clone() {
                            let ui = ui.clone();
                            tokio::spawn(async move { post(&ui, Event::Update(c.app_latest().await)); });
                        }
                    }
                    _ = tick.tick() => {
                        if let Some(c) = client.clone() {
                            post(&ui, Event::Machines(c.machines().await));
                            post(&ui, Event::Notices(c.notifications(started_at()).await));
                        }
                    }
                    cmd = rx.recv() => {
                        let Some(cmd) = cmd else { break };
                        match cmd {
                            Cmd::Configure(s) => match api::Client::new(&s.backend_url, &s.token) {
                                Ok(c) => {
                                    client = Some(c.clone());
                                    post(&ui, Event::Machines(c.machines().await));
                                    let ui = ui.clone();
                                    tokio::spawn(async move { post(&ui, Event::Update(c.app_latest().await)); });
                                }
                                Err(e) => post(&ui, Event::Status(e)),
                            },
                            Cmd::Refresh => match client.clone() {
                                Some(c) => {
                                    // Keep the refresh spinner visible for a moment even when the backend answers at once.
                                    let started = Instant::now();
                                    let list = c.machines().await;
                                    tokio::time::sleep(REFRESH_SPIN.saturating_sub(started.elapsed())).await;
                                    post(&ui, Event::Machines(list));
                                    post(&ui, Event::Notices(c.notifications(started_at()).await));
                                }
                                None => post(&ui, Event::Machines(Err("Not connected: set the backend URL and token in Settings.".into()))),
                            },
                            Cmd::Power { id, action } => match client.clone() {
                                Some(c) => {
                                    let result = c.power(&id, &action).await;
                                    post(&ui, Event::Power { id, action, result });
                                    post(&ui, Event::Machines(c.machines().await));
                                    post(&ui, Event::Notices(c.notifications(started_at()).await));
                                }
                                None => post(&ui, Event::Status("Not connected: set the backend URL and token in Settings.".into())),
                            },
                            Cmd::Logs => {
                                if let Some(c) = client.clone() {
                                    post(&ui, Event::Logs(c.logs(started_at()).await));
                                }
                            }
                            // Docker calls can take seconds when a machine is down, so they run beside the poll loop.
                            Cmd::Containers { id } => {
                                if let Some(c) = client.clone() {
                                    let ui = ui.clone();
                                    tokio::spawn(async move {
                                        let result = c.containers(&id).await;
                                        post(&ui, Event::Containers { id, result });
                                    });
                                }
                            }
                            Cmd::ContainerAction { id, container, action } => {
                                if let Some(c) = client.clone() {
                                    let ui = ui.clone();
                                    tokio::spawn(async move {
                                        let result = c.container_action(&id, &container, &action).await.map(|r| r.message);
                                        post(&ui, Event::ContainerAction(result));
                                        let list = c.containers(&id).await;
                                        post(&ui, Event::Containers { id, result: list });
                                    });
                                }
                            }
                            Cmd::ContainerLogs { id, container } => {
                                if let Some(c) = client.clone() {
                                    let ui = ui.clone();
                                    tokio::spawn(async move {
                                        let result = c.container_logs(&id, &container).await;
                                        post(&ui, Event::ContainerLogs(result));
                                    });
                                }
                            }
                        }
                    }
                }
            }
        });
    });
}

fn post(ui: &slint::Weak<AppWindow>, event: Event) {
    let _ = ui.upgrade_in_event_loop(move |ui| handle(&ui, event));
}

/// UI thread only.
fn handle(ui: &AppWindow, event: Event) {
    match event {
        Event::Machines(Ok(list)) => {
            ui.set_refreshing(false);
            LAST.with(|l| *l.borrow_mut() = Some((list.clone(), Instant::now())));
            ui.set_connected(true);
            ui.set_connection_text("Connected".into());
            render(ui, &list);
        }
        Event::Machines(Err(err)) => {
            ui.set_refreshing(false);
            ui.set_connected(false);
            let last = LAST.with(|l| l.borrow().clone());
            match last {
                Some((list, when)) => {
                    let age = when.elapsed().as_secs();
                    let ago = if age < 120 { format!("{age}s") } else { format!("{} min", age / 60) };
                    ui.set_connection_text(format!("Disconnected, data from {ago} ago").into());
                    render(ui, &list);
                }
                None => ui.set_connection_text("Disconnected".into()),
            }
            ui.set_status_text(err.into());
        }
        Event::Power { id, action, result } => match result {
            Ok(reply) => {
                if action == "start" {
                    PENDING.with(|p| {
                        p.borrow_mut().insert(
                            id.clone(),
                            Pending {
                                since: Instant::now(),
                                timeout: reply.timeout_seconds.map(Duration::from_secs),
                                message: reply.timeout_message.clone(),
                            },
                        );
                    });
                }
                ui.set_status_text(format!("{id}: {}", reply.message).into());
            }
            Err(err) => ui.set_status_text(format!("{id} {action} failed: {err}").into()),
        },
        Event::Logs(Ok(entries)) => ui.set_logs(logs_model(&entries)),
        Event::Logs(Err(err)) => ui.set_status_text(format!("Logs: {err}").into()),
        Event::Notices(Ok(list)) => {
            ui.set_notify_count(list.len() as i32);
            ui.set_notes(notes_model(&list));
        }
        Event::Notices(Err(_)) => {} // retried on the next tick; the connection line already shows outages
        Event::Update(Ok(release)) => match release.version {
            Some(v) if update::is_newer(&v, env!("CARGO_PKG_VERSION")) => {
                ui.set_update_text(format!("Update {v} available").into());
                ui.set_update_url(release.download_url.unwrap_or_default().into());
            }
            _ => {
                ui.set_update_text("".into());
                ui.set_update_url("".into());
            }
        },
        Event::Update(Err(_)) => {} // checked again in an hour
        Event::Status(text) => ui.set_status_text(text.into()),
        Event::Containers { id, result } => {
            if selected_id(ui).as_deref() != Some(id.as_str()) {
                return; // the user has opened another machine since this request
            }
            match result {
                Ok(list) => {
                    ui.set_containers_error("".into());
                    ui.set_containers(containers_model(&list));
                }
                Err(err) => {
                    // Unreachable is shown as an error, never as "no containers".
                    ui.set_containers(ModelRc::new(VecModel::from(Vec::<ContainerRow>::new())));
                    ui.set_containers_error(err.into());
                }
            }
        }
        Event::ContainerAction(Ok(message)) => ui.set_containers_message(message.into()),
        Event::ContainerAction(Err(err)) => ui.set_containers_message(format!("Failed: {err}").into()),
        Event::ContainerLogs(Ok(text)) => ui.set_container_logs(text.into()),
        Event::ContainerLogs(Err(err)) => ui.set_container_logs(format!("Could not read logs: {err}").into()),
    }
}

/// Builds the rows for the UI. Clears pending starts once the machine is online.
fn render(ui: &AppWindow, machines: &[api::Machine]) {
    PENDING.with(|p| {
        let mut p = p.borrow_mut();
        for m in machines {
            if m.status == "online" {
                p.remove(&m.id);
            }
        }
    });

    let rows: Vec<MachineData> = PENDING.with(|p| {
        let p = p.borrow();
        machines
            .iter()
            .map(|m| {
                let (starting, starting_text) = match p.get(&m.id) {
                    Some(pending) => match (pending.timeout, &pending.message) {
                        (Some(limit), Some(msg)) if pending.since.elapsed() > limit => (false, msg.clone()),
                        _ => (true, "Starting...".to_string()),
                    },
                    None => (false, String::new()),
                };
                to_row(m, starting, starting_text)
            })
            .collect()
    });
    ui.set_machines(ModelRc::new(VecModel::from(rows)));
}

/// Sidebar icon (embedded, see assets.rs). Decoded once and cached; UI thread only.
fn machine_icon(id: &str) -> Option<Image> {
    thread_local! {
        static ICONS: RefCell<HashMap<String, Option<Image>>> = RefCell::new(HashMap::new());
    }
    ICONS.with(|cache| {
        cache
            .borrow_mut()
            .entry(id.to_string())
            .or_insert_with(|| {
                assets::icon(id).and_then(|bytes| Image::load_from_data(bytes, Some("png")).ok())
            })
            .clone()
    })
}

/// Machine picture (embedded thumbnail, see assets.rs). Decoded once and cached; UI thread only.
fn machine_image(id: &str) -> Option<Image> {
    thread_local! {
        static IMAGES: RefCell<HashMap<String, Option<Image>>> = RefCell::new(HashMap::new());
    }
    IMAGES.with(|cache| {
        cache
            .borrow_mut()
            .entry(id.to_string())
            .or_insert_with(|| {
                assets::thumb(id).and_then(|bytes| Image::load_from_data(bytes, Some("png")).ok())
            })
            .clone()
    })
}

fn to_row(m: &api::Machine, starting: bool, starting_text: String) -> MachineData {
    let online = m.status == "online";
    let has = |action: &str| m.actions.iter().any(|a| a == action);
    let dash = "—";

    let cpu_text = m.cpu_percent.map(|c| format!("{c:.1}%")).unwrap_or_else(|| dash.into());
    let cpu_fraction = m.cpu_percent.map(|c| (c / 100.0).clamp(0.0, 1.0) as f32).unwrap_or(0.0);

    let ram_text = match (m.ram_used_mb, m.ram_total_mb) {
        (Some(used), Some(total)) => format!("{:.1} / {:.1} GB", used / 1024.0, total / 1024.0),
        _ => dash.into(),
    };
    let ram_fraction = match (m.ram_used_mb, m.ram_total_mb) {
        (Some(used), Some(total)) if total > 0.0 => (used / total).clamp(0.0, 1.0) as f32,
        _ => 0.0,
    };
    let ram_percent_text = match (m.ram_used_mb, m.ram_total_mb) {
        (Some(_), Some(total)) if total > 0.0 => format!("{:.1}%", ram_fraction * 100.0),
        _ => dash.into(),
    };

    let empty_text = match m.status.as_str() {
        "offline" => "Offline",
        "unknown" => "Unreachable",
        _ => "",
    };

    let (status_label, status_color) = if starting {
        ("STARTING...", grey())
    } else {
        match m.status.as_str() {
            "online" => ("ONLINE", green()),
            "offline" => ("OFFLINE", red()),
            _ => ("UNKNOWN", grey()),
        }
    };

    let (ssh_visible, ssh_enabled, ssh_hint) = match (&m.ssh, &m.ssh_hint) {
        (Some(_), _) => (true, online, String::new()),
        (None, Some(hint)) => (true, false, hint.clone()),
        (None, None) => (false, false, String::new()),
    };

    let warning = |action: &str| m.warnings.get(action).cloned().unwrap_or_default();
    let problems = m
        .problems
        .iter()
        .map(|p| format!("{}: {}", p.action, p.message))
        .collect::<Vec<_>>()
        .join("\n");
    let notes = if m.notes.is_empty() {
        "No notes".to_string()
    } else {
        m.notes.iter().map(|n| format!("• {n}")).collect::<Vec<_>>().join("\n")
    };
    let initial = m.name.chars().next().map(|c| c.to_uppercase().to_string()).unwrap_or_default();

    let picture = machine_image(&m.id);
    let icon = machine_icon(&m.id);
    MachineData {
        has_image: picture.is_some(),
        image: picture.unwrap_or_default(),
        has_icon: icon.is_some(),
        icon: icon.unwrap_or_default(),
        id: m.id.clone().into(),
        name: m.name.clone().into(),
        initial: initial.into(),
        kind: kind_label(&m.kind).into(),
        kind_long: kind_long(&m.kind).into(),
        status: m.status.clone().into(),
        status_label: status_label.into(),
        status_color,
        cpu_text: cpu_text.into(),
        cpu_fraction,
        ram_text: ram_text.into(),
        ram_percent_text: ram_percent_text.into(),
        ram_fraction,
        empty_text: empty_text.into(),
        local_ip: m.local_ip.clone().unwrap_or_else(|| dash.into()).into(),
        tailscale_ip: m.tailscale_ip.clone().unwrap_or_else(|| dash.into()).into(),
        description: m.description.clone().into(),
        notes: notes.into(),
        can_start: has("start") && !starting,
        can_shutdown: has("shutdown"),
        can_reboot: has("reboot"),
        problems_text: problems.into(),
        shutdown_warning: warning("shutdown").into(),
        reboot_warning: warning("reboot").into(),
        ssh_visible,
        ssh_enabled,
        ssh_hint: ssh_hint.into(),
        starting_text: starting_text.into(),
        has_docker: m.modules.iter().any(|module| module == "docker"),
    }
}

fn kind_long(kind: &str) -> &'static str {
    match kind {
        "boxes" => "Host",
        "vm" => "Virtual Machine",
        "pi" => "Raspberry Pi",
        _ => "Unknown",
    }
}

fn kind_label(kind: &str) -> &'static str {
    match kind {
        "boxes" => "BOX",
        "vm" => "VM",
        "pi" => "PI",
        _ => "?",
    }
}

fn notes_model(entries: &[api::Notice]) -> ModelRc<NoteRow> {
    let rows: Vec<NoteRow> = entries
        .iter()
        .map(|n| NoteRow {
            time: n.time.get(11..19).unwrap_or(n.time.as_str()).into(),
            level: n.level.to_uppercase().into(),
            message: n.message.clone().into(),
            color: match n.level.as_str() {
                "error" => red(),
                "warning" => amber(),
                _ => light_grey(),
            },
        })
        .collect();
    ModelRc::new(VecModel::from(rows))
}

fn amber() -> Color {
    Color::from_rgb_u8(0xe0, 0xb8, 0x4d)
}

/// The id of the machine selected in the UI, if any. UI thread only.
fn selected_id(ui: &AppWindow) -> Option<String> {
    let index = usize::try_from(ui.get_selected()).ok()?;
    ui.get_machines().row_data(index).map(|m| m.id.to_string())
}

fn containers_model(list: &[api::Container]) -> ModelRc<ContainerRow> {
    let rows: Vec<ContainerRow> = list
        .iter()
        .map(|c| ContainerRow {
            id: c.id.clone().into(),
            name: c.name.clone().into(),
            image: c.image.clone().into(),
            state: c.state.clone().into(),
            running: c.running,
            color: match c.state.as_str() {
                "running" => green(),
                "restarting" | "paused" => amber(),
                "dead" => red(),
                _ => grey(),
            },
        })
        .collect();
    ModelRc::new(VecModel::from(rows))
}

fn logs_model(entries: &[api::LogEntry]) -> ModelRc<LogRow> {
    let rows: Vec<LogRow> = entries
        .iter()
        .map(|e| LogRow {
            time: e.time.get(11..19).unwrap_or(e.time.as_str()).into(),
            level: e.level.clone().into(),
            message: e.message.clone().into(),
            color: match e.level.as_str() {
                "ERROR" | "CRITICAL" => red(),
                "WARNING" => white(),
                _ => light_grey(),
            },
        })
        .collect();
    ModelRc::new(VecModel::from(rows))
}
