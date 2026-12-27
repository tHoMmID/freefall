//! Runs inside the upstream Windows e2e test crate, reusing its real backends.
use super::*;

const INITIAL: &str = r#"state selection=0 trim=0 length=8 lane=1 rect=150,194,260,222 label="Label: " locked="Locked original""#;
const TRIMMED_AND_LABELLED: &str = r#"state selection=1 trim=1 length=5 lane=1 rect=150,194,220,222 label="Label: Cut A" locked="Locked original""#;
const FINISHED: &str = r#"state selection=1 trim=1 length=5 lane=2 rect=358,234,428,262 label="Label: Cut A" locked="Locked original""#;

type CaptureRecord = (TargetBinding, [u32; 2], [f64; 4]);

struct FixtureCapture {
    inner: Box<dyn Capture>,
    target: TargetBinding,
    hwnd: isize,
    bounds: [i32; 4],
    dpi: u32,
    frames: Rc<RefCell<Vec<CaptureRecord>>>,
}

fn client_geometry(handle: isize) -> Result<([i32; 4], u32), String> {
    use windows::Win32::Foundation::{HWND, POINT, RECT};
    use windows::Win32::Graphics::Gdi::ClientToScreen;
    use windows::Win32::UI::{HiDpi::GetDpiForWindow, WindowsAndMessaging::GetClientRect};

    let hwnd = HWND(handle as *mut _);
    let mut rect = RECT::default();
    // SAFETY: read-only queries on the disposable fixture's window.
    unsafe { GetClientRect(hwnd, &mut rect) }.map_err(|_| "fixture client rect unavailable")?;
    let mut origin = POINT { x: rect.left, y: rect.top };
    let mut corner = POINT { x: rect.right, y: rect.bottom };
    // SAFETY: both mutable points are initialized and belong to this call.
    if !unsafe { ClientToScreen(hwnd, &mut origin) }.as_bool() || !unsafe { ClientToScreen(hwnd, &mut corner) }.as_bool() {
        return Err("fixture client origin unavailable".into());
    }
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    Ok(([origin.x, origin.y, corner.x, corner.y], dpi))
}

impl Capture for FixtureCapture {
    fn refresh(&mut self) { self.inner.refresh(); }
    fn displays(&self) -> Vec<DisplayInfo> { self.inner.displays() }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> { self.inner.display_bounds(display) }
    fn windows(&self) -> Vec<WindowInfo> { self.inner.windows() }
    fn password_manager_windows(&self) -> Vec<[f64; 4]> { self.inner.password_manager_windows() }
    fn password_manager_windows_for(&self, pid: Option<u32>) -> Vec<[f64; 4]> {
        self.inner.password_manager_windows_for(pid)
    }
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        if client_geometry(self.hwnd)? != (self.bounds, self.dpi) {
            return Err("fixture client geometry changed during the task".into());
        }
        if plan.keep.is_none() || plan.target_pid != Some(self.target.pid) {
            return Err("capture left the authorized fixture".into());
        }
        let frame = self.inner.grab(display, plan)?;
        if frame.owner != Some(self.target) {
            return Err("frame owner differs from the fixture process".into());
        }
        let mut seen = self.frames.borrow_mut();
        let size = [frame.width, frame.height];
        if seen.last() != Some(&(self.target, size, plan.region)) {
            println!("PHASE03 native_capture display={display} bounds={:?} region={:?} keep={:?} jpeg={size:?} dpi={}",
                self.display_bounds(display), plan.region, plan.keep, self.dpi);
        }
        seen.push((self.target, size, plan.region));
        Ok(frame)
    }
}

fn escape_twice(hwnd: isize) -> bool {
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP, SendInput, VK_ESCAPE,
    };
    use windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow;

    let input = |flags| INPUT { r#type: INPUT_KEYBOARD, Anonymous: INPUT_0 { ki: KEYBDINPUT {
        wVk: VK_ESCAPE, wScan: 0, dwFlags: flags, time: 0, dwExtraInfo: 0,
    } } };
    let records = [input(KEYBD_EVENT_FLAGS(0)), input(KEYEVENTF_KEYUP)];
    for _ in 0..2 {
        // SAFETY: stimulus only, on the authorized disposable desktop, with the exact fixture in front.
        if unsafe { GetForegroundWindow() }.0 as isize != hwnd {
            return false;
        }
        assert_eq!(unsafe { SendInput(&records, size_of::<INPUT>() as i32) }, 2);
        std::thread::sleep(Duration::from_millis(60));
    }
    true
}

#[test]
fn private_fixture_session() {
    assert!(enabled(), "Phase 03 requires the authorized runner");
    let case = std::env::var("FREEFALL_PHASE03_CASE").unwrap();
    let script = repo().join(".scratch").join(format!("phase03-{case}.txt"));
    std::fs::create_dir_all(script.parent().unwrap()).unwrap();
    std::fs::write(&script, "1 2 3 4\n").unwrap();
    let (_brain, url) = brain(&script);
    win::init().unwrap();
    let fx = fixture();
    let target = TargetBinding { pid: fx.pid, start_time: win::probe::start_time(fx.pid).expect("fixture process ended") };
    let (hwnd, outer) = fixture_window(target);
    let (client, dpi) = client_geometry(hwnd).unwrap();
    let [left, top, right, bottom] = client;
    println!("PHASE03 window dpi={dpi} outer={outer:?} client={client:?}");
    if dpi != 96 || right <= left || bottom <= top {
        println!("PHASE03 blocked reason=fixture geometry at 100 percent unavailable");
        return;
    }
    let mut b = win::backends(Some(target), true).unwrap();
    let trees = Rc::new(RefCell::new(Vec::new()));
    let frames = Rc::new(RefCell::new(Vec::new()));
    b.ax = Box::new(RecordingAx { inner: b.ax, trees: trees.clone(), reads: Default::default() });
    b.capture = Box::new(FixtureCapture { inner: b.capture, target, hwnd, bounds: client, dpi, frames: frames.clone() });
    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private { display: 1, binding: target, name: "freefall-fixture".into() };
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, b);
    let created = c.start(Duration::from_secs(10)).unwrap();
    assert_eq!(created.provider.as_deref(), Some("fake:scripted"));
    if case == "stop" {
        let monitor = win::monitor::Monitor::start().unwrap();
        c.set_user_monitor(Box::new(move || monitor.drain()));
    }
    assert_eq!(fx.out.recv_timeout(Duration::from_secs(3)).unwrap(), INITIAL);
    assert!(c.capture_once().unwrap());
    let (owner, [width, height], region) = *frames.borrow().last().unwrap();
    assert_eq!(owner, target);
    let (table, _) = privacy::element_table(trees.borrow().last().unwrap(), target, [width, height]);
    let button = |title| table.iter().find(|e| e.title.as_deref() == Some(title)).and_then(|e| e.n).unwrap();
    let field = |id| {
        use windows::Win32::Foundation::HWND;
        use windows::Win32::UI::WindowsAndMessaging::GetDlgItem;
        // SAFETY: ID belongs to the known fixture, no actions are sent.
        let control = unsafe { GetDlgItem(Some(HWND(hwnd as *mut _)), id) }.unwrap();
        let ([x1, y1, x2, y2], _) = client_geometry(control.0 as isize).unwrap();
        let x = ((f64::from(x1 + x2) / 2.0 - region[0]) * f64::from(width) / region[2]).floor() as i64;
        let y = ((f64::from(y1 + y2) / 2.0 - region[1]) * f64::from(height) / region[3]).floor() as i64;
        let row = table.iter().find(|e| e.role == "field" && (e.x..e.x+e.w).contains(&x) && (e.y..e.y+e.h).contains(&y))
            .unwrap_or_else(|| panic!("synthetic field id={id} target=({x},{y}) absent from the fixture table"));
        println!("PHASE03 field id={id} client=[{x1},{y1},{x2},{y2}] capture_center=[{x},{y}] row={:?} row_rect=[{},{},{},{}]",
            row.n, row.x, row.y, row.w, row.h);
        row.n.unwrap()
    };
    std::fs::write(&script, format!("{} {} {} {} {left} {top} {right} {bottom}\n",
        button("Select clip"), button("Trim to five"), field(3), field(4))).unwrap();

    let request = match case.as_str() {
        "editing" => "Select the clip, trim it to five, label it Cut A, and drag it to lane two in the fixture.",
        "stop" => "Wait, then select the clip in the fixture.",
        _ => panic!("unknown case"),
    };
    c.send_text(request).unwrap();
    let deadline = Instant::now() + Duration::from_secs(52);
    let mut last_capture = Instant::now();
    let mut state = String::from(INITIAL);
    let mut terminal = String::new();
    let mut stopped_cmd = None;
    let mut quiet_until = None;
    let mut drag_ids = Vec::new();
    let mut canary_wires = 0;
    while Instant::now() < deadline {
        c.poll_user().unwrap();
        let event = c.pump(Duration::from_millis(45)).unwrap();
        if let Some(BrainEvent::Commands(batch)) = &event {
            for command in &batch.cmds {
                assert_ne!(command.mode, Some(Mode::Drive));
                println!("PHASE03 wire verb={} id={} frame={:?} mode={:?}", command.line.split_whitespace().next().unwrap_or("empty"),
                    command.cmd_id, command.frame_seq, command.mode);
                if command.line.starts_with("drag ") {
                    drag_ids.push(command.cmd_id.clone());
                }
                canary_wires += usize::from(case == "stop" && command.line.starts_with("click "));
                if case == "stop" && command.line == "wait 4500" && stopped_cmd.is_none() {
                    if !escape_twice(hwnd) {
                        println!("PHASE03 blocked reason=fixture lost foreground before Escape stimulus");
                        return;
                    }
                    stopped_cmd = Some(command.cmd_id.clone());
                    quiet_until = Some(Instant::now() + Duration::from_millis(4800));
                }
            }
        }
        if let Some(BrainEvent::TaskUpdated(t)) = event
            && !matches!(t.state.as_str(), "active" | "queued" | "pending" | "running") {
            terminal = t.state;
        }
        while let Ok(readback) = fx.out.try_recv() {
            assert!(readback.starts_with("state "));
            println!("PHASE03 readback {readback}");
            state = readback;
        }
        if case == "editing" && !terminal.is_empty() {
            break;
        }
        if case == "stop" && stopped_cmd.is_none() && !terminal.is_empty() {
            break;
        }
        if case == "stop" && quiet_until.is_some_and(|end| Instant::now() >= end) {
            break;
        }
        if !c.stopped() && last_capture.elapsed() >= Duration::from_millis(135) {
            c.capture_once().unwrap();
            last_capture = Instant::now();
        }
    }
    println!("PHASE03 final case={case} terminal={terminal} stopped={} drag_wires={} canary_wires={canary_wires} {state}", c.stopped(), drag_ids.len());
    assert!(frames.borrow().iter().all(|(owner, _, _)| *owner == target));
    for result in &c.results {
        let via = result.observed.as_ref().and_then(|o| o["via"].as_str());
        println!("PHASE03 result id={} ok={} via={via:?} error={:?}", result.cmd_id, result.ok, result.error);
    }
    match case.as_str() {
        "editing" => {
            let via = |name| c.results.iter().filter(|r| r.ok && r.observed.as_ref()
                .and_then(|o| o["via"].as_str()) == Some(name)).count();
            let refused = c.results.iter().filter(|r| !r.ok && r.error.as_deref()
                .is_some_and(|why| why.contains("read-only"))).count();
            println!("PHASE03 editing ax_press={} ax_value={} read_only_refusals={refused}", via("ax-press"), via("ax-value"));
            assert_eq!((via("ax-press"), via("ax-value"), refused), (2, 1, 1));
            match terminal.as_str() {
                "done" => assert_eq!(state, FINISHED, "done requires exact drag and trim geometry"),
                "stopped" => assert_eq!(state, TRIMMED_AND_LABELLED, "a refused drag must leave the clip in place"),
                _ => panic!("editing returned no terminal outcome"),
            }
            let acknowledged = c.results.iter().find(|r| drag_ids.contains(&r.cmd_id));
            println!("PHASE03 drag lane_changed={} command_dispatched={} acknowledged={:?}",
                state == FINISHED, !drag_ids.is_empty(), acknowledged.map(|r| r.ok));
        }
        "stop" => {
            let id = stopped_cmd.expect("the real client received no pending wait");
            let rejected = c.results.iter().any(|r| r.cmd_id == id && !r.ok && r.error.as_deref()
                .is_some_and(|why| why.contains("interrupted by the user")));
            println!("PHASE03 interruption queued_wait_rejected={rejected} canary_wires={canary_wires}");
            assert!(c.stopped() && rejected && canary_wires == 0);
            assert_eq!(state, INITIAL);
            assert_eq!(terminal, "stopped");
        }
        _ => unreachable!(),
    }
    println!("PHASE03 case_complete={case}");
}
