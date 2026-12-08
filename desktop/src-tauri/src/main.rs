#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod notifications;

use reqwest::Client;
use serde::Deserialize;
use serde_json::json;
use std::collections::HashSet;
use std::fmt::Write;
use std::io::Write as IoWrite;
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Mutex,
};
use std::time::Duration;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    webview::NewWindowResponse,
    AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent,
};
use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
use tauri_plugin_shell::{
    process::{CommandChild, CommandEvent},
    ShellExt,
};
use tokio::sync::{oneshot, watch};

const PORT_MARKER: &str = "HA_DESKTOP_READY ";
const TOKEN_HEADER: &str = "X-HA-Desktop-Token";
const START_TIMEOUT: Duration = Duration::from_secs(55);
const STOP_TIMEOUT: Duration = Duration::from_secs(20);
const MAX_ARTIFACT_BYTES: usize = 64 * 1024 * 1024;

#[derive(Clone)]
struct Endpoint {
    port: u16,
    token: String,
    window: String,
}

impl Endpoint {
    fn origin(&self) -> String {
        format!("http://127.0.0.1:{}", self.port)
    }

    fn url(&self, path: &str) -> Url {
        Url::parse(&format!("{}{path}", self.origin())).expect("fixed local endpoint")
    }

    fn ipc_origin_pattern(&self) -> String {
        // The custom IPC protocol receives an Origin header without the page path.
        format!("{}/*", self.origin())
    }

    fn matches(&self, url: &Url) -> bool {
        url.scheme() == "http"
            && url.host_str() == Some("127.0.0.1")
            && url.port() == Some(self.port)
            && url.username().is_empty()
            && url.password().is_none()
            && url.path() == "/workspace/"
    }
}

struct Engine {
    endpoint: Endpoint,
    child: CommandChild,
    stopped: watch::Receiver<bool>,
}

#[derive(Clone, Deserialize)]
struct Approval {
    task_id: String,
    session_id: Option<String>,
}

#[derive(Deserialize)]
struct PendingApprovals {
    approvals: Vec<Approval>,
}

#[derive(Default)]
struct Desktop {
    engine: tokio::sync::Mutex<Option<Engine>>,
    active: Mutex<Option<Endpoint>>,
    pending: Mutex<Vec<Approval>>,
    restarting: AtomicBool,
    exiting: AtomicBool,
    may_exit: AtomicBool,
}

fn http_client() -> Client {
    Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(3))
        .build()
        .expect("fixed loopback HTTP options")
}

fn fresh_token() -> Result<String, String> {
    let mut bytes = [0_u8; 32];
    getrandom::fill(&mut bytes).map_err(|_| "无法生成启动凭据。".to_owned())?;
    let mut token = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        write!(token, "{byte:02x}").expect("write to String");
    }
    Ok(token)
}

fn ready_port(line: &[u8]) -> Option<u16> {
    let line = std::str::from_utf8(line)
        .ok()?
        .trim_end_matches(['\r', '\n']);
    let raw = line.strip_prefix(PORT_MARKER)?;
    if raw.is_empty() || !raw.bytes().all(|byte| byte.is_ascii_digit()) {
        return None;
    }
    raw.parse::<u16>().ok().filter(|port| *port != 0)
}

fn installation_directory(resources: &Path) -> PathBuf {
    #[cfg(target_os = "macos")]
    if let Some(bundle) = resources
        .ancestors()
        .find(|directory| directory.extension().is_some_and(|ext| ext == "app"))
    {
        return bundle.to_path_buf();
    }
    #[cfg(target_os = "linux")]
    if let Some(app_image) = std::env::var_os("APPDIR")
        .map(PathBuf::from)
        .and_then(|path| path.canonicalize().ok())
        .filter(|path| resources.starts_with(path) && path.join("AppRun").is_file())
    {
        return app_image;
    }
    resources.to_path_buf()
}

async fn spawn_engine(app: &AppHandle) -> Result<Engine, String> {
    let resources = app
        .path()
        .resource_dir()
        .map_err(|_| "无法定位安装包中的 Python 引擎。")?;
    let installed = installation_directory(&resources);
    let directory = resources.join("engine");
    let token = fresh_token()?;
    let (mut lines, child) = app
        .shell()
        .sidecar("human-agent-engine")
        .map_err(|_| "找不到安装包中的引擎启动器。")?
        .arg(directory.as_os_str())
        .env("HUMAN_AGENT_DESKTOP", "1")
        .env("HUMAN_AGENT_DESKTOP_PARENT_PIPE", "1")
        .env("HUMAN_AGENT_DESKTOP_INSTALL_DIR", installed.as_os_str())
        .env("HUMAN_AGENT_SERVER_PORT", "0")
        .env("HUMAN_AGENT_AUTH_TOKEN", &token)
        .env("HUMAN_AGENT_ENABLE_CLI_ORGANS", "0")
        .set_process_group(true)
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| "无法启动安装包中的 Python 引擎。")?;
    let port = tokio::time::timeout(START_TIMEOUT, async {
        while let Some(event) = lines.recv().await {
            match event {
                CommandEvent::Stdout(line) => {
                    if let Some(port) = ready_port(&line) {
                        return Some(port);
                    }
                }
                CommandEvent::Terminated(_) => return None,
                _ => {}
            }
        }
        None
    })
    .await
    .map_err(|_| "引擎在启动时限内未就绪。")?
    .ok_or_else(|| "Python 引擎在提供服务前退出。".to_owned())?;

    let (send_stopped, stopped) = watch::channel(false);
    tauri::async_runtime::spawn(async move {
        while let Some(event) = lines.recv().await {
            if matches!(event, CommandEvent::Terminated(_)) {
                break;
            }
        }
        let _ = send_stopped.send(true);
    });
    let endpoint = Endpoint {
        port,
        window: format!("workspace-{}", &token[..12]),
        token,
    };
    http_client()
        .get(endpoint.url("/api/system/notifications"))
        .header(TOKEN_HEADER, &endpoint.token)
        .send()
        .await
        .and_then(reqwest::Response::error_for_status)
        .map_err(|_| "引擎已绑定回环端口，但鉴权检查未通过。")?;
    Ok(Engine {
        endpoint,
        child,
        stopped,
    })
}

async fn stop_engine(engine: Engine) {
    let Engine {
        endpoint,
        child,
        mut stopped,
    } = engine;
    if !*stopped.borrow() {
        let _ = http_client()
            .post(endpoint.url("/api/system/shutdown"))
            .header(TOKEN_HEADER, &endpoint.token)
            .header("Content-Type", "application/json")
            .body("{}")
            .send()
            .await;
        if tokio::time::timeout(STOP_TIMEOUT, stopped.wait_for(|value| *value))
            .await
            .is_err()
        {
            let _ = tauri::async_runtime::spawn_blocking(move || child.kill()).await;
        }
    }
}

fn show_window(
    app: &AppHandle,
    endpoint: &Endpoint,
    focus: Option<&Approval>,
) -> Result<(), String> {
    if let Some(window) = app.get_webview_window(&endpoint.window) {
        if let Some(approval) = focus {
            window
                .navigate(approval_url(endpoint, approval))
                .map_err(|_| "无法定位待审批操作。")?;
        }
        window.show().map_err(|_| "无法打开工作台。")?;
        let _ = window.unminimize();
        let _ = window.set_focus();
        return Ok(());
    }

    let origin = endpoint.origin();
    let capability = json!({
        "identifier": &endpoint.window,
        "local": false,
        "remote": {"urls": [endpoint.ipc_origin_pattern()]},
        "webviews": [&endpoint.window],
        "permissions": [
            "allow-desktop-pick-workspace",
            "allow-desktop-restart",
            "allow-desktop-request-notifications",
            "allow-desktop-save-artifact"
        ]
    })
    .to_string();
    app.add_capability(capability.as_str())
        .map_err(|_| "无法配置工作台的调用权限。")?;
    let start = focus.map_or_else(
        || endpoint.url("/workspace/"),
        |approval| approval_url(endpoint, approval),
    );
    let navigation = endpoint.clone();
    let script = format!(
        "if (window.top === window.self && window.location.origin === {origin:?} && window.location.pathname === '/workspace/') {{ Object.defineProperty(window, '__HUMAN_AGENT_DESKTOP__', {{ value: Object.freeze({{ token: {token:?} }}) }}); }}",
        token = endpoint.token,
    );
    let window = WebviewWindowBuilder::new(app, &endpoint.window, WebviewUrl::External(start))
        .title("Human Agent")
        .inner_size(1200.0, 820.0)
        .min_inner_size(750.0, 550.0)
        .disable_drag_drop_handler()
        .initialization_script(script)
        .on_navigation(move |next| navigation.matches(next) || next.as_str() == "about:srcdoc")
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .build()
        .map_err(|_| "无法创建桌面工作台。")?;
    let closing = window.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            api.prevent_close();
            let _ = closing.hide();
        }
    });
    Ok(())
}

fn approval_url(endpoint: &Endpoint, approval: &Approval) -> Url {
    let mut url = endpoint.url("/workspace/");
    let mut params = url.query_pairs_mut();
    if let Some(session_id) = &approval.session_id {
        params.append_pair("session_id", session_id);
    }
    params.append_pair("approval_id", &approval.task_id);
    drop(params);
    url
}

fn reveal(app: &AppHandle, selected: Option<&str>, open_pending: bool) {
    let state = app.state::<Desktop>();
    let endpoint = state.active.lock().unwrap().clone();
    let approval = if open_pending {
        let pending = state.pending.lock().unwrap();
        match selected {
            Some(key) => pending.iter().find(|entry| entry.task_id == key).cloned(),
            None => pending.first().cloned(),
        }
    } else {
        None
    };
    if let Some(endpoint) = endpoint {
        if let Err(message) = show_window(app, &endpoint, approval.as_ref()) {
            show_failure(app, &message);
        }
    }
}

fn show_failure(app: &AppHandle, message: &str) {
    app.dialog()
        .message(message)
        .title("Human Agent")
        .kind(MessageDialogKind::Error)
        .show(|_| {});
}

async fn watch_approvals(app: AppHandle, endpoint: Endpoint, mut stopped: watch::Receiver<bool>) {
    let client = http_client();
    let mut seen = HashSet::new();
    while !*stopped.borrow() {
        if let Ok(response) = client
            .get(endpoint.url("/api/system/notifications"))
            .header(TOKEN_HEADER, &endpoint.token)
            .send()
            .await
            .and_then(reqwest::Response::error_for_status)
        {
            if let Ok(data) = response.json::<PendingApprovals>().await {
                let state = app.state::<Desktop>();
                let active = state.active.lock().unwrap();
                if active.as_ref().map(|current| current.port) != Some(endpoint.port) {
                    break;
                }
                let approvals: Vec<Approval> = data.approvals.into_iter().take(64).collect();
                let now: HashSet<String> = approvals
                    .iter()
                    .map(|entry| entry.task_id.clone())
                    .collect();
                *state.pending.lock().unwrap() = approvals;
                drop(active);
                for task_id in now.difference(&seen) {
                    notifications::show(&app, task_id);
                }
                seen = now;
            }
        }
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(2)) => {}
            _ = stopped.changed() => break,
        }
    }

    let state = app.state::<Desktop>();
    let mut active = state.active.lock().unwrap();
    if active.as_ref().map(|current| current.port) == Some(endpoint.port)
        && *stopped.borrow()
        && !state.exiting.load(Ordering::Acquire)
        && !state.restarting.load(Ordering::Acquire)
    {
        *active = None;
        drop(active);
        if let Some(window) = app.get_webview_window(&endpoint.window) {
            let _ = window.destroy();
        }
        show_failure(&app, "后台引擎已退出。请从系统托盘重新启动 Human Agent。");
    }
}

async fn start_or_restart(app: AppHandle) {
    let state = app.state::<Desktop>();
    let mut current = state.engine.lock().await;
    let old = state.active.lock().unwrap().take();
    state.pending.lock().unwrap().clear();
    if let Some(endpoint) = old {
        if let Some(window) = app.get_webview_window(&endpoint.window) {
            let _ = window.destroy();
        }
    }
    if let Some(engine) = current.take() {
        stop_engine(engine).await;
    }
    if !state.exiting.load(Ordering::Acquire) {
        match spawn_engine(&app).await {
            Ok(engine) => {
                let endpoint = engine.endpoint.clone();
                let stopped = engine.stopped.clone();
                *state.active.lock().unwrap() = Some(endpoint.clone());
                if let Err(message) = show_window(&app, &endpoint, None) {
                    *state.active.lock().unwrap() = None;
                    stop_engine(engine).await;
                    show_failure(&app, &message);
                } else {
                    *current = Some(engine);
                    tauri::async_runtime::spawn(watch_approvals(app.clone(), endpoint, stopped));
                }
            }
            Err(message) => show_failure(&app, &message),
        }
    }
    state.restarting.store(false, Ordering::Release);
}

fn begin_restart(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<Desktop>();
    if state.exiting.load(Ordering::Acquire) || state.restarting.swap(true, Ordering::AcqRel) {
        return Err("后台引擎正在切换，请稍候。".into());
    }
    tauri::async_runtime::spawn(start_or_restart(app.clone()));
    Ok(())
}

fn begin_exit(app: &AppHandle) {
    let state = app.state::<Desktop>();
    if state.exiting.swap(true, Ordering::AcqRel) {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let state = app.state::<Desktop>();
        let mut current = state.engine.lock().await;
        *state.active.lock().unwrap() = None;
        if let Some(engine) = current.take() {
            stop_engine(engine).await;
        }
        state.may_exit.store(true, Ordering::Release);
        app.exit(0);
    });
}

fn workspace_endpoint(window: &WebviewWindow) -> Result<Endpoint, String> {
    let state = window.state::<Desktop>();
    let active = state.active.lock().unwrap().clone();
    active
        .filter(|endpoint| {
            endpoint.window == window.label()
                && window.url().is_ok_and(|url| endpoint.matches(&url))
        })
        .ok_or_else(|| "此命令只能从当前工作台调用。".into())
}

#[tauri::command]
async fn desktop_pick_workspace(window: WebviewWindow) -> Result<Option<String>, String> {
    workspace_endpoint(&window)?;
    let (send, receive) = oneshot::channel();
    window
        .dialog()
        .file()
        .set_title("选择工作区")
        .pick_folder(move |selection| {
            let _ = send.send(selection.and_then(|path| path.into_path().ok()));
        });
    let path = receive.await.map_err(|_| "无法打开目录选择器。")?;
    path.map(|path| {
        path.into_os_string()
            .into_string()
            .map_err(|_| "此目录名不能以文本表示。".into())
    })
    .transpose()
}

#[tauri::command]
async fn desktop_restart(window: WebviewWindow) -> Result<(), String> {
    workspace_endpoint(&window)?;
    begin_restart(window.app_handle())
}

#[tauri::command]
async fn desktop_request_notifications(window: WebviewWindow) -> Result<bool, String> {
    workspace_endpoint(&window)?;
    Ok(notifications::request(window.app_handle()).await)
}

fn artifact_url(endpoint: &Endpoint, task_id: &str, index: u16) -> Result<Url, String> {
    if task_id.is_empty()
        || task_id.len() > 64
        || !task_id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_' || byte == b'-')
        || index > 999
    {
        return Err("任务文件编号无效。".into());
    }
    Ok(endpoint.url(&format!("/api/task-files/{task_id}/{index}")))
}

async fn read_artifact(endpoint: &Endpoint, url: Url) -> Result<Vec<u8>, String> {
    let mut response = http_client()
        .get(url)
        .header(TOKEN_HEADER, &endpoint.token)
        .send()
        .await
        .map_err(|_| "无法读取任务文件。")?;
    match response.status().as_u16() {
        200 => {}
        409 => return Err("任务文件已被修改，原版本不可用。".into()),
        413 => return Err("任务文件超过 64 MiB 的桌面读取上限。".into()),
        _ => return Err("无法读取任务文件。".into()),
    }
    let length = response
        .content_length()
        .filter(|length| *length <= MAX_ARTIFACT_BYTES as u64)
        .ok_or_else(|| "任务文件大小超出限制。".to_owned())? as usize;
    let mut contents = Vec::with_capacity(length);
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "无法读取完整的任务文件。")?
    {
        if contents.len() + chunk.len() > length {
            return Err("任务文件大小异常。".into());
        }
        contents.extend_from_slice(&chunk);
    }
    if contents.len() != length {
        return Err("无法读取完整的任务文件。".into());
    }
    Ok(contents)
}

fn save_new_artifact(path: &Path, contents: &[u8]) -> std::io::Result<()> {
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?;
    let result = file.write_all(contents).and_then(|()| file.sync_all());
    if result.is_err() {
        drop(file);
        let _ = std::fs::remove_file(path);
    }
    result
}

#[tauri::command]
async fn desktop_save_artifact(
    window: WebviewWindow,
    task_id: String,
    index: u16,
    display_name: String,
) -> Result<(), String> {
    let endpoint = workspace_endpoint(&window)?;
    let url = artifact_url(&endpoint, &task_id, index)?;
    let contents = read_artifact(&endpoint, url).await?;
    let display_name = if display_name.is_empty()
        || display_name.len() > 255
        || matches!(display_name.as_str(), "." | "..")
        || display_name
            .chars()
            .any(|ch| ch.is_control() || r#"\/:*?"<>|"#.contains(ch))
    {
        "task-artifact"
    } else {
        &display_name
    };
    let (send, receive) = oneshot::channel();
    window
        .dialog()
        .file()
        .set_title("保存任务文件")
        .set_file_name(display_name)
        .save_file(move |choice| {
            let _ = send.send(choice.and_then(|path| path.into_path().ok()));
        });
    if let Some(path) = receive.await.map_err(|_| "无法打开文件保存窗口。")? {
        tauri::async_runtime::spawn_blocking(move || save_new_artifact(&path, &contents))
            .await
            .map_err(|_| "无法保存任务文件。")?
            .map_err(|error| match error.kind() {
                std::io::ErrorKind::AlreadyExists => "该文件已存在，请选择其他文件名。",
                _ => "无法写入所选位置。",
            })?;
    }
    Ok(())
}

fn tray(app: &AppHandle) -> tauri::Result<()> {
    let show = MenuItem::with_id(app, "show", "打开工作台", true, None::<&str>)?;
    let pending = MenuItem::with_id(app, "pending", "查看待审批", true, None::<&str>)?;
    let restart = MenuItem::with_id(app, "restart", "重新启动引擎", true, None::<&str>)?;
    let exit = MenuItem::with_id(app, "exit", "退出 Human Agent", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show, &pending, &restart, &exit])?;
    let mut icon = TrayIconBuilder::with_id("human-agent")
        .menu(&menu)
        .tooltip("Human Agent")
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show" => reveal(app, None, false),
            "pending" => reveal(app, None, true),
            "restart" => {
                let _ = begin_restart(app);
            }
            "exit" => begin_exit(app),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if matches!(
                event,
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                }
            ) {
                reveal(tray.app_handle(), None, false);
            }
        });
    if let Some(image) = app.default_window_icon() {
        icon = icon.icon(image.clone());
    }
    icon.build(app)?;
    Ok(())
}

#[cfg(target_os = "macos")]
fn main_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    use tauri::menu::{MenuItemKind, PredefinedMenuItem, Submenu};

    let menu = Menu::default(app)?;
    if let Some(MenuItemKind::Submenu(application)) = menu.remove_at(0)? {
        let quit = MenuItem::with_id(app, "app-quit", "退出 Human Agent", true, Some("Cmd+Q"))?;
        let custom = Submenu::with_items(
            app,
            "Human Agent",
            true,
            &[
                &PredefinedMenuItem::about(app, None, None)?,
                &PredefinedMenuItem::separator(app)?,
                &PredefinedMenuItem::services(app, None)?,
                &PredefinedMenuItem::separator(app)?,
                &PredefinedMenuItem::hide(app, None)?,
                &PredefinedMenuItem::hide_others(app, None)?,
                &PredefinedMenuItem::separator(app)?,
                &quit,
            ],
        )?;
        menu.insert(&custom, 0)?;
        drop(application);
    }
    Ok(menu)
}

fn main() -> tauri::Result<()> {
    let builder = tauri::Builder::default()
        .manage(Desktop::default())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            desktop_pick_workspace,
            desktop_restart,
            desktop_request_notifications,
            desktop_save_artifact
        ])
        .setup(|app| {
            notifications::initialize(app.handle());
            tray(app.handle())?;
            let _ = begin_restart(app.handle());
            Ok(())
        });
    #[cfg(target_os = "macos")]
    let builder = builder.menu(main_menu).on_menu_event(|app, event| {
        if event.id == "app-quit" {
            begin_exit(app);
        }
    });
    let app = builder.build(tauri::generate_context!())?;

    app.run(|handle, event| match event {
        RunEvent::ExitRequested { api, code, .. } => {
            let state = handle.state::<Desktop>();
            if !state.may_exit.load(Ordering::Acquire) {
                api.prevent_exit();
                // Wry requests an implicit exit when a restart or crash closes the last window.
                if code.is_some()
                    || (state.active.lock().unwrap().is_some()
                        && !state.restarting.load(Ordering::Acquire))
                {
                    begin_exit(handle);
                }
            }
        }
        #[cfg(target_os = "macos")]
        RunEvent::Reopen {
            has_visible_windows: false,
            ..
        } => reveal(handle, None, false),
        _ => {}
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_a_precise_ready_record() {
        assert_eq!(ready_port(b"HA_DESKTOP_READY 39123\n"), Some(39123));
        assert_eq!(ready_port(b"log HA_DESKTOP_READY 39123"), None);
        assert_eq!(ready_port(b"HA_DESKTOP_READY 0"), None);
        assert_eq!(ready_port(b"HA_DESKTOP_READY 39123 secret"), None);
        assert_eq!(ready_port(b"HA_DESKTOP_READY 65536"), None);
    }

    #[test]
    fn webview_navigation_is_scoped_to_exact_workspace_origin() {
        let endpoint = Endpoint {
            port: 39823,
            token: "generated".into(),
            window: "main".into(),
        };
        for address in [
            "http://127.0.0.1:39824/workspace/",
            "https://127.0.0.1:39823/workspace/",
            "http://localhost:39823/workspace/",
            "http://127.0.0.1:39823/redirect",
            "http://user:pass@127.0.0.1:39823/workspace/",
        ] {
            assert!(!endpoint.matches(&Url::parse(address).unwrap()));
        }
        assert!(endpoint.matches(&endpoint.url("/workspace/?session_id=foo&approval_id=bar")));
        assert_eq!(
            artifact_url(&endpoint, "task-123", 42).unwrap().path(),
            "/api/task-files/task-123/42"
        );
        assert!(artifact_url(&endpoint, "not/a/task", 0).is_err());
        assert!(artifact_url(&endpoint, "task", 1000).is_err());
    }

    #[test]
    fn native_ipc_accepts_the_origin_header_from_its_own_port() {
        use tauri::utils::acl::RemoteUrlPattern;

        let endpoint = Endpoint {
            port: 39823,
            token: "fixture".into(),
            window: "workspace-fixture".into(),
        };
        let pattern: RemoteUrlPattern = endpoint.ipc_origin_pattern().parse().unwrap();
        assert!(pattern.test(&endpoint.url("/")));
        assert!(pattern.test(&endpoint.url("/workspace/")));
        assert!(!pattern.test(&Url::parse("http://127.0.0.1:39824/").unwrap()));
        assert!(!endpoint.matches(&endpoint.url("/")));
    }

    #[test]
    fn saving_an_artifact_preserves_existing_files() {
        let directory =
            std::env::temp_dir().join(format!("ha-artifact-{}", fresh_token().unwrap()));
        std::fs::create_dir(&directory).unwrap();
        let path = directory.join("report.txt");
        save_new_artifact(&path, b"first").unwrap();
        let error = save_new_artifact(&path, b"second").unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::AlreadyExists);
        assert_eq!(std::fs::read(&path).unwrap(), b"first");
        std::fs::remove_dir_all(directory).unwrap();
    }

    #[test]
    fn tokens_come_from_os_randomness_and_are_url_free() {
        let first = fresh_token().unwrap();
        let second = fresh_token().unwrap();
        assert_eq!(first.len(), 64);
        assert!(first.bytes().all(|byte| byte.is_ascii_hexdigit()));
        assert_ne!(first, second);
        let endpoint = Endpoint {
            port: 39823,
            token: first.clone(),
            window: "main".into(),
        };
        let approval = Approval {
            task_id: "try#one".into(),
            session_id: Some("personal space".into()),
        };
        let url = approval_url(&endpoint, &approval);
        assert!(endpoint.matches(&url));
        assert!(!url.as_str().contains(&first));
        assert_eq!(url.query_pairs().nth(1).unwrap().1.as_ref(), "try#one");
    }
}
