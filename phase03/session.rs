//! Runs inside the upstream Windows e2e test crate, reusing its real backends.
use super::*;

const INITIAL: &str = r#"state selection=0 trim=0 length=8 lane=1 rect=150,194,260,222 label="Label: " locked="Locked original""#;
const TRIMMED_AND_LABELLED: &str = r#"state selection=1 trim=1 length=5 lane=1 rect=150,194,220,222 label="Label: Cut A" locked="Locked original""#;
const FINISHED: &str = r#"state selection=1 trim=1 length=5 lane=2 rect=358,234,428,262 label="Label: Cut A" locked="Locked original""#;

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
    let (hwnd, [left, top, right, bottom]) = fixture_window(target);
    let dpi = unsafe { windows::Win32::UI::HiDpi::GetDpiForWindow(windows::Win32::Foundation::HWND(hwnd as *mut _)) };
    println!("PHASE03 window dpi={dpi} width={} height={}", right-left, bottom-top);
    if dpi != 96 || [right-left, bottom-top] != [640, 340] {
        println!("PHASE03 blocked reason=fixture geometry at 100 percent unavailable");
        return;
    }
    let mut b = win::backends(Some(target), true).unwrap();
    let trees = Rc::new(RefCell::new(Vec::new()));
    let frames = Rc::new(RefCell::new(Vec::new()));
    b.ax = Box::new(RecordingAx { inner: b.ax, trees: trees.clone(), reads: Default::default() });
    b.capture = Box::new(RecordingCapture { inner: b.capture, frames: frames.clone() });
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
    let (owner, width, height) = *frames.borrow().last().unwrap();
    assert_eq!(owner, Some(target));
    let (table, _) = privacy::element_table(trees.borrow().last().unwrap(), target, [width, height]);
    let button = |title| table.iter().find(|e| e.title.as_deref() == Some(title)).and_then(|e| e.n).unwrap();
    let field = |y| table.iter().find(|e| e.role == "field" && (e.y-y as i64).abs() <= 14).and_then(|e| e.n)
        .unwrap_or_else(|| panic!("synthetic field at {y} absent from the fixture table"));
    std::fs::write(&script, format!("{} {} {} {} {left} {top} {right} {bottom}\n",
        button("Select clip"), button("Trim to five"), field(72), field(120))).unwrap();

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
    assert!(frames.borrow().iter().all(|(owner, _, _)| *owner == Some(target)));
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
