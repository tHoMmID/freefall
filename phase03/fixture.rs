//! Synthetic Win32 editor. Only its window procedure can change fixture state.
use std::cell::Cell;
use std::io::{self, Write};

use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{BeginPaint, COLOR_WINDOW, CreateSolidBrush, DeleteObject, EndPaint, FillRect,
    HBRUSH, InvalidateRect, PAINTSTRUCT};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::{PCWSTR, w};

const SELECT: i32 = 1;
const TRIM: i32 = 2;
const LOCKED: i32 = 3;
const LABEL: i32 = 4;
const INITIAL_LABEL: &str = "Label: ";

#[derive(Clone, Copy, Default)]
struct Timeline {
    selections: u32,
    trims: u32,
    moved: bool,
    held: bool,
    travelled: bool,
}

thread_local! {
    static TIMELINE: Cell<Timeline> = Cell::new(Timeline::default());
    static TICKS: Cell<u32> = const { Cell::new(0) };
    static STATE: std::cell::RefCell<String> = const { std::cell::RefCell::new(String::new()) };
}

fn field(hwnd: HWND, id: i32) -> String {
    // SAFETY: the controls and buffer belong to this fixture.
    unsafe {
        let child = GetDlgItem(Some(hwnd), id).unwrap();
        let mut buf = [0u16; 128];
        let n = GetWindowTextW(child, &mut buf);
        String::from_utf16_lossy(&buf[..n.max(0) as usize])
    }
}

fn observe(hwnd: HWND, model: Timeline) {
    let label = field(hwnd, LABEL);
    let locked = field(hwnd, LOCKED);
    let length = if model.trims == 0 { 8 } else { 5 };
    let lane = if model.moved { 2 } else { 1 };
    let state = format!("selection={} trim={} length={length} lane={lane} label={label:?} locked={locked:?}",
        model.selections, model.trims);
    STATE.with(|previous| {
        if *previous.borrow() != state {
            println!("state {state}");
            let _ = io::stdout().flush();
            *previous.borrow_mut() = state;
            // SAFETY: invalidate only the synthetic window.
            let _ = unsafe { InvalidateRect(Some(hwnd), None, false) };
        }
    });
}

extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    let mut model = TIMELINE.with(Cell::get);
    match msg {
        WM_COMMAND if ((wp.0 >> 16) & 0xffff) as u32 == BN_CLICKED => {
            match (wp.0 & 0xffff) as i32 {
                SELECT => model.selections += 1,
                TRIM if model.selections == 1 => model.trims += 1,
                _ => return LRESULT(0),
            }
        }
        WM_LBUTTONDOWN | WM_MOUSEMOVE | WM_LBUTTONUP => {
            let x = (lp.0 as u16 as i16) as i32;
            let y = ((lp.0 >> 16) as u16 as i16) as i32;
            if msg == WM_LBUTTONDOWN {
                model.held = model.selections == 1 && (150..260).contains(&x) && (190..225).contains(&y);
                model.travelled = false;
            } else if msg == WM_MOUSEMOVE && model.held && wp.0 & 1 != 0 && x > 270 {
                model.travelled = true;
            } else if msg == WM_LBUTTONUP {
                if model.held && model.travelled && (360..510).contains(&x) && (230..275).contains(&y) {
                    model.moved = true;
                }
                model.held = false;
            }
        }
        WM_TIMER => {
            observe(hwnd, model);
            if TICKS.with(|ticks| { ticks.set(ticks.get() + 1); ticks.get() }) >= 2400 {
                // SAFETY: quit this fixture's message loop.
                unsafe { PostQuitMessage(0) };
            }
            return LRESULT(0);
        }
        WM_PAINT => {
            let marker = match (model.selections != 0, model.trims != 0, field(hwnd, LABEL) != INITIAL_LABEL) {
                (false, _, _) => COLORREF(0x2525be),
                (true, false, _) => COLORREF(0x28a528),
                (true, true, false) => COLORREF(0xd03527),
                (true, true, true) => COLORREF(0x20d9e4),
            };
            // SAFETY: paint on the fixture's client area, free each owned brush.
            unsafe {
                let mut paint = PAINTSTRUCT::default();
                let dc = BeginPaint(hwnd, &mut paint);
                for (rect, color) in [
                    (RECT { left: 0, top: 0, right: 640, bottom: 340 }, COLORREF(0xf0f0f0)),
                    (RECT { left: 8, top: 8, right: 105, bottom: 320 }, marker),
                    (RECT { left: 130, top: 180, right: 600, bottom: 280 }, COLORREF(0x706050)),
                    (RECT { left: if model.moved { 365 } else { 150 }, top: if model.moved { 236 } else { 194 },
                            right: if model.moved { 465 } else if model.trims > 0 { 220 } else { 260 },
                            bottom: if model.moved { 266 } else { 222 } }, COLORREF(0xe8ae62)),
                ] {
                    let brush = CreateSolidBrush(color);
                    FillRect(dc, &rect, brush);
                    let _ = DeleteObject(brush.into());
                }
                let _ = EndPaint(hwnd, &paint);
            }
            return LRESULT(0);
        }
        WM_DESTROY => {
            // SAFETY: quit this fixture's message loop.
            unsafe { PostQuitMessage(0) };
            return LRESULT(0);
        }
        // SAFETY: default window handling for other messages.
        _ => return unsafe { DefWindowProcW(hwnd, msg, wp, lp) },
    }
    TIMELINE.with(|state| state.set(model));
    LRESULT(0)
}

fn main() -> windows::core::Result<()> {
    // SAFETY: ordinary windows and message loop owned by this disposable process.
    unsafe {
        let instance = GetModuleHandleW(None)?;
        let class = w!("FreefallSyntheticEditor");
        let wc = WNDCLASSW {
            lpfnWndProc: Some(wndproc), hInstance: instance.into(), lpszClassName: class,
            hCursor: LoadCursorW(None, IDC_ARROW)?, hbrBackground: HBRUSH((COLOR_WINDOW.0 + 1) as isize as *mut _),
            ..Default::default()
        };
        RegisterClassW(&wc);
        let hwnd = CreateWindowExW(WINDOW_EX_STYLE(0), class, w!("Freefall Synthetic Editor"),
            WS_POPUP | WS_CLIPCHILDREN, 120, 120, 640, 340, None, None, Some(instance.into()), None)?;
        let child = |kind: PCWSTR, title: PCWSTR, style: WINDOW_STYLE, id: i32, x, y, width| {
            CreateWindowExW(WINDOW_EX_STYLE(0), kind, title, WS_CHILD | WS_VISIBLE | WS_TABSTOP | style,
                x, y, width, 32, Some(hwnd), Some(HMENU(id as isize as *mut _)), None, None)
        };
        child(w!("BUTTON"), w!("Select clip"), WINDOW_STYLE(BS_PUSHBUTTON as u32), SELECT, 135, 20, 150)?;
        child(w!("BUTTON"), w!("Trim to five"), WINDOW_STYLE(BS_PUSHBUTTON as u32), TRIM, 315, 20, 150)?;
        child(w!("EDIT"), w!("Locked original"), WS_BORDER | WINDOW_STYLE(ES_READONLY as u32), LOCKED, 135, 72, 330)?;
        child(w!("EDIT"), w!("Label: "), WS_BORDER, LABEL, 135, 120, 330)?;
        let _ = ShowWindow(hwnd, SW_SHOW);
        SetTimer(Some(hwnd), 1, 50, None);
        println!("ready pid={}", std::process::id());
        let _ = io::stdout().flush();
        observe(hwnd, Timeline::default());
        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    Ok(())
}
