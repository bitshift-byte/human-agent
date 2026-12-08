use tauri::AppHandle;

#[cfg(target_os = "macos")]
mod platform {
    use super::AppHandle;
    use std::{
        ffi::{c_char, c_void, CStr, CString},
        sync::OnceLock,
    };
    use tokio::sync::oneshot;

    static APP: OnceLock<AppHandle> = OnceLock::new();

    unsafe extern "C" {
        fn ha_initialize_notifications(callback: extern "C" fn(*const c_char)) -> bool;
        fn ha_request_notifications(
            context: *mut c_void,
            callback: extern "C" fn(*mut c_void, bool),
        );
        fn ha_send_approval_notice(identifier: *const c_char);
    }

    extern "C" fn activate(key: *const c_char) {
        if key.is_null() {
            return;
        }
        let Ok(value) = (unsafe { CStr::from_ptr(key) }).to_str() else {
            return;
        };
        if let Some(app) = APP.get() {
            let chosen = value.to_owned();
            let view = app.clone();
            let _ = app.run_on_main_thread(move || crate::reveal(&view, Some(&chosen), true));
        }
    }

    extern "C" fn permission(context: *mut c_void, granted: bool) {
        // The Objective-C bridge calls the completion once for each requested context.
        let tx = unsafe { Box::from_raw(context.cast::<oneshot::Sender<bool>>()) };
        let _ = tx.send(granted);
    }

    pub fn initialize(app: &AppHandle) {
        if APP.set(app.clone()).is_ok() {
            unsafe {
                ha_initialize_notifications(activate);
            }
        }
    }

    pub async fn request(app: &AppHandle) -> bool {
        let (tx, rx) = oneshot::channel();
        if app
            .run_on_main_thread(move || unsafe {
                ha_request_notifications(Box::into_raw(Box::new(tx)).cast(), permission);
            })
            .is_err()
        {
            return false;
        }
        tokio::time::timeout(std::time::Duration::from_secs(30), rx)
            .await
            .ok()
            .and_then(Result::ok)
            .unwrap_or(false)
    }

    pub fn show(app: &AppHandle, task: &str) {
        if let Ok(value) = CString::new(task) {
            let _ = app.run_on_main_thread(move || unsafe {
                ha_send_approval_notice(value.as_ptr());
            });
        }
    }
}

#[cfg(target_os = "linux")]
mod platform {
    use super::AppHandle;
    use notify_rust::{get_capabilities, Notification, Timeout};

    pub fn initialize(_app: &AppHandle) {}

    pub async fn request(_app: &AppHandle) -> bool {
        tauri::async_runtime::spawn_blocking(|| get_capabilities().is_ok())
            .await
            .unwrap_or(false)
    }

    pub fn show(app: &AppHandle, task: &str) {
        let view = app.clone();
        let key = task.to_owned();
        std::thread::spawn(move || {
            let handle = Notification::new()
                .appname("Human Agent")
                .summary("Human Agent")
                .body("有待确认的操作")
                .action("default", "打开审批")
                .timeout(Timeout::Milliseconds(10_000))
                .show();
            if let Ok(handle) = handle {
                handle.wait_for_action(|action| {
                    if action == "default" {
                        let changed = view.clone();
                        let _ = view
                            .run_on_main_thread(move || crate::reveal(&changed, Some(&key), true));
                    }
                });
            }
        });
    }
}

#[cfg(windows)]
mod platform {
    use super::AppHandle;
    use windows::{
        core::{w, HSTRING},
        Data::Xml::Dom::XmlDocument,
        Foundation::TypedEventHandler,
        Win32::UI::Shell::SetCurrentProcessExplicitAppUserModelID,
        UI::Notifications::{ToastNotification, ToastNotificationManager},
    };

    const APP_ID: &str = "org.human-agent.desktop";

    pub fn initialize(_app: &AppHandle) {
        unsafe {
            let _ = SetCurrentProcessExplicitAppUserModelID(w!("org.human-agent.desktop"));
        }
    }

    pub async fn request(_app: &AppHandle) -> bool {
        ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from(APP_ID)).is_ok()
    }

    pub fn show(app: &AppHandle, task: &str) {
        let view = app.clone();
        let key = task.to_owned();
        let _ = app.run_on_main_thread(move || {
            let result = (|| -> windows::core::Result<()> {
                let document = XmlDocument::new()?;
                document.LoadXml(&HSTRING::from(
                    "<toast><visual><binding template='ToastGeneric'><text>Human Agent</text><text>有待确认的操作</text></binding></visual></toast>"
                ))?;
                let toast = ToastNotification::CreateToastNotification(&document)?;
                toast.Activated(&TypedEventHandler::new(move |_, _| {
                    let changed = view.clone();
                    let approval = key.clone();
                    let _ = view.run_on_main_thread(move || crate::reveal(&changed, Some(&approval), true));
                    Ok(())
                }))?;
                ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from(APP_ID))?.Show(&toast)
            })();
            if let Err(error) = result {
                eprintln!("Human Agent notification unavailable: {error}");
            }
        });
    }
}

pub use platform::{initialize, request, show};
