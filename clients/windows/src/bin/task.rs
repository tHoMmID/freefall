//! One explicitly approved Windows desktop task. A new process is required for a new target or task.
#![cfg_attr(windows, windows_subsystem = "console")]

#[cfg(not(windows))]
fn main() {
    eprintln!("This Windows task worker requires Windows.");
    std::process::exit(2);
}

#[cfg(windows)]
fn main() {
    if let Err(error) = windows_task::run() {
        println!("ERROR {error}");
        std::process::exit(1);
    }
}

#[cfg(windows)]
mod windows_task {
    use std::io::{self, BufRead, Write};
    use std::net::TcpListener;
    use std::path::{Path, PathBuf};
    use std::sync::{Arc, atomic::{AtomicBool, Ordering}};
    use std::time::{Duration, Instant};

    use freefall_client_core::owner;
    use freefall_client_core::backend::{Accessibility, AxAction};
    use freefall_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
    use freefall_client_core::protocol::{AxElement, BrainEvent, Mode};
    use freefall_client_core::transport::WsTransport;
    use freefall_client_core::{Client, ClientConfig};
    use freefall_windows::{CLIENT_NAME, brain::StartedBrain, win};
    use windows::Win32::Foundation::HWND;
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, IDYES, IsWindowVisible, MB_DEFBUTTON2,
        MB_ICONWARNING, MB_YESNO, MessageBoxW};
    use windows::core::{HSTRING, w};

    struct ScopedAx<G> {
        inner: Box<dyn Accessibility>, guard: G, hwnd: isize,
        mapping: Option<([f64; 4], [u32; 2])>,
    }

    impl<G: Fn() -> Result<(), String>> Accessibility for ScopedAx<G> {
        fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
            (self.guard)()?;
            let tree = self.inner.tree(target, region, frame)?;
            self.mapping = Some((region, frame));
            Ok(tree)
        }
        fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
            use freefall_client_core::plan::Mapping;
            use windows::Win32::Foundation::POINT;
            use windows::Win32::UI::WindowsAndMessaging::{GA_ROOT, GetAncestor, WindowFromPoint};

            (self.guard)()?;
            let (region, frame) = self.mapping.ok_or("No current frame for this element")?;
            let (x, y) = Mapping { region, frame }.to_global(element.x + element.w / 2, element.y + element.h / 2)?;
            // SAFETY: check the actual window under the element before delegating UI Automation.
            let root = unsafe { GetAncestor(WindowFromPoint(POINT { x: x.floor() as i32, y: y.floor() as i32 }), GA_ROOT) };
            if root.0 as isize != self.hwnd { return Err("off_target_window".into()); }
            self.inner.act(target, element, action)
        }
    }

    fn identity(handle: isize) -> Option<TargetBinding> {
        let window = HWND(handle as *mut _);
        // SAFETY: identity and visibility are read-only window queries.
        if !unsafe { IsWindowVisible(window) }.as_bool() { return None; }
        let pid = win::probe::pid_of(window);
        win::probe::start_time(pid).map(|start_time| TargetBinding { pid, start_time })
    }

    fn foreground(handle: isize, target: TargetBinding) -> bool {
        // SAFETY: read-only foreground query.
        unsafe { GetForegroundWindow() }.0 as isize == handle && identity(handle) == Some(target)
    }

    fn announce(message: &str) {
        println!("{message}");
        let _ = io::stdout().flush();
    }

    fn test_runner() -> bool {
        [("GITHUB_ACTIONS", "true"), ("RUNNER_ENVIRONMENT", "github-hosted"),
         ("RUNNER_OS", "Windows"), ("RUNNER_ARCH", "X64"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
         ("FREEFALL_PHASE04_TEST", "fixture-only")]
            .iter().all(|(name, value)| std::env::var(name).as_deref() == Ok(value))
    }

    fn start_brain(python: &Path, launcher: &Path, provider: &str, token: &str) -> Result<(StartedBrain, String), String> {
        let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0)).map_err(|e| e.to_string())?;
        let address = listener.local_addr().map_err(|e| e.to_string())?;
        let mut command = std::process::Command::new(python);
        command.env_clear();
        for name in ["SystemRoot", "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA"] {
            if let Some(value) = std::env::var_os(name) { command.env(name, value); }
        }
        command.args(["-I", "-B"]).arg(launcher).arg(provider).arg(address.port().to_string());
        command.env(owner::TOKEN_ENV, token);
        drop(listener);
        let brain = StartedBrain::start(command, address, Duration::from_secs(20))?;
        Ok((brain, owner::url(address)))
    }

    pub fn run() -> Result<(), String> {
        let mut args = std::env::args_os().skip(1);
        let python = PathBuf::from(args.next().ok_or("Missing local Python path")?);
        let launcher = PathBuf::from(args.next().ok_or("Missing local brain launcher")?);
        let provider = args.next().and_then(|s| s.into_string().ok()).ok_or("Missing local model")?;
        let handle = args.next().and_then(|s| s.into_string().ok()).and_then(|s| s.parse::<isize>().ok())
            .filter(|h| *h != 0).ok_or("Invalid target window")?;
        let expected_pid = args.next().and_then(|s| s.into_string().ok()).and_then(|s| s.parse::<u32>().ok())
            .ok_or("Missing target process")?;
        let expected_start = args.next().and_then(|s| s.into_string().ok()).and_then(|s| s.parse::<u64>().ok())
            .ok_or("Missing target process creation time")?;
        if args.next().is_some() { return Err("Unexpected task arguments".into()); }
        let scripted = provider == "fake:scripted" && test_runner();
        let local = provider.strip_prefix("ollama:").is_some_and(|model| !model.is_empty() && model.len() < 120 &&
            model.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_.:/".contains(&b)));
        if !scripted && !local { return Err("Choose a local Ollama model".into()); }
        let mut request = String::new();
        io::stdin().lock().read_line(&mut request).map_err(|e| e.to_string())?;
        let request = request.trim();
        if request.is_empty() || request.len() > 2000 || request.chars().any(char::is_control) {
            return Err("Enter one task of up to 2,000 bytes".into());
        }

        win::init()?;
        let target = identity(handle).ok_or("The target window closed")?;
        if target.pid != expected_pid || target.start_time != expected_start || target.pid == std::process::id() {
            return Err("The selected target changed".into());
        }
        let image = win::probe::image_path(target.pid).ok_or("Cannot identify the selected app")?;
        let app = Path::new(&image).file_name().and_then(|s| s.to_str()).ok_or("Cannot identify the app name")?;
        if let Some(why) = freefall_windows::winlist::private_target_refusal(app) { return Err(why); }
        if !win::probe::windows().iter().any(|(hwnd, window)| *hwnd == handle && window.owner == target && window.on_screen) {
            return Err("The selected window is unavailable for Private capture".into());
        }
        if scripted && !app.eq_ignore_ascii_case("freefall-fixture.exe") { return Err("Only the test fixture is authorized".into()); }

        let cancelled = Arc::new(AtomicBool::new(false));
        let stop = cancelled.clone();
        std::thread::spawn(move || {
            let mut line = String::new();
            let _ = io::stdin().lock().read_line(&mut line);
            stop.store(true, Ordering::SeqCst);
        });
        let prompt = HSTRING::from(format!("Allow Drive for this task only?\n\nApp: {app} (PID {})\nTask: {request}\n\nFreefall will share this app's windows and task text with {provider} on this computer. It may move the mouse and type in the chosen window. Bring that window to the front after you approve. Use Stop or press Esc twice to stop.", target.pid));
        // SAFETY: the text is owned for the duration of this native modal consent dialog.
        if unsafe { MessageBoxW(None, &prompt, w!("Freefall — approve one Drive task"), MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2) } != IDYES {
            announce("DENIED");
            return Ok(());
        }
        if cancelled.load(Ordering::SeqCst) {
            announce("STOPPED");
            return Ok(());
        }
        let monitor = win::monitor::Monitor::start()?;
        let mut arbiter = freefall_client_core::safety::InputArbiter::new();
        let token = owner::random_hex()?;
        let (_brain, url) = start_brain(&python, &launcher, &provider, &token)?;
        let deadline = Instant::now() + Duration::from_secs(12);
        announce("FOCUS Bring the approved app to the foreground");
        while !foreground(handle, target) {
            use freefall_client_core::safety::Decision;
            if cancelled.load(Ordering::SeqCst) || monitor.drain().into_iter().any(|event| arbiter.observe(event, false) == Decision::KillAll) {
                announce("STOPPED");
                return Ok(());
            }
            if Instant::now() >= deadline { return Err("The approved window did not come to the foreground".into()); }
            std::thread::sleep(Duration::from_millis(25));
        }
        if cancelled.load(Ordering::SeqCst) {
            announce("STOPPED");
            return Ok(());
        }

        let guard = move || {
            if !cancelled.load(Ordering::SeqCst) && foreground(handle, target) && win::monitor::user_input_count() != u64::MAX {
                Ok(())
            } else {
                Err("Drive permission ended or the approved window lost focus".into())
            }
        };
        guard()?;
        let mut backend = win::backends(Some(target), false)?;
        backend.input = Box::new(win::input::WinInput::for_window(handle, guard.clone()));
        backend.ax = Box::new(ScopedAx { inner: backend.ax, guard: guard.clone(), hwnd: handle, mapping: None });
        let mut config = ClientConfig::new(CLIENT_NAME);
        config.mode = Mode::Drive;
        config.scope = CaptureScope::Private { display: 1, binding: target, name: app.to_owned() };
        config.drive_consent = true;
        config.owner_token = Some(token);
        let mut client = Client::new(config, WsTransport::connect(&url, Duration::from_secs(3))?, backend);
        client.set_user_monitor(Box::new(move || monitor.drain()));
        let outcome = (|| {
            let created = client.start(Duration::from_secs(4))?;
            if created.provider.as_deref() != Some(provider.as_str()) || created.decider.as_deref() != Some("local")
                || created.stt.as_deref() != Some("off") {
                return Err("The authenticated brain did not report the approved local provider".into());
            }
            guard()?;
            if !client.capture_once()? { return Err("No private frame from the approved app".into()); }
            client.send_text(request)?;
            announce("STARTED");
            let deadline = Instant::now() + Duration::from_secs(60);
            let mut frame_due = Instant::now();
            while Instant::now() < deadline {
                if guard().is_err() || client.poll_user()? != freefall_client_core::safety::Decision::Ignore || client.stopped() {
                    return Ok("STOPPED");
                }
                match client.pump(Duration::from_millis(45))? {
                    Some(BrainEvent::TaskUpdated(task)) if task.state == "done" => return Ok("FINISHED"),
                    Some(BrainEvent::TaskUpdated(task)) if task.state == "stopped" => return Ok("STOPPED"),
                    Some(BrainEvent::Error(error)) => return Err(error.message),
                    _ => {}
                }
                if Instant::now() >= frame_due {
                    guard()?;
                    if !client.capture_once()? { return Err("The approved target no longer has a private frame".into()); }
                    frame_due = Instant::now() + Duration::from_millis(210);
                }
            }
            Err("The task reached its time limit".into())
        })();
        let _ = client.stop();
        announce(outcome?);
        Ok(())
    }
}
