use crate::host::{self, MIB};
use rfd::{FileDialog, MessageButtons, MessageDialog, MessageDialogResult};
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    env,
    fs::{self, File},
    io::{self, Write},
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    thread,
};
use tao::{
    dpi::LogicalSize,
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy},
    window::{Window, WindowBuilder},
};
use wry::{NewWindowResponse, WebContext, WebView, WebViewBuilder, http::Response};

enum Message {
    Input(String),
    Done(u64, io::Result<Value>),
    Timeout,
}
struct Workbench {
    root: PathBuf,
    settings: PathBuf,
    prefs: Value,
    snapshot: Option<Value>,
    active: Option<Arc<AtomicBool>>,
    loaded: bool,
    dirty: bool,
    closing: bool,
    smoke: bool,
    events: EventLoopProxy<Message>,
}

fn assets(path: &str) -> Response<Cow<'static, [u8]>> {
    let (mime, content): (&str, &[u8]) = match path {
        "/index.html" => (
            "text/html; charset=utf-8",
            include_bytes!("../../../ui/index.html"),
        ),
        "/workbench.css" => ("text/css", include_bytes!("../../../ui/workbench.css")),
        "/data.js" => ("text/javascript", include_bytes!("../../../ui/data.js")),
        "/verification.js" => (
            "text/javascript",
            include_bytes!("../../../ui/verification.js"),
        ),
        "/workbench.js" => (
            "text/javascript",
            include_bytes!("../../../ui/workbench.js"),
        ),
        "/plot.js" => ("text/javascript", include_bytes!("../../../ui/plot.js")),
        _ => {
            return Response::builder()
                .status(404)
                .body(Cow::Borrowed(&[][..]))
                .unwrap();
        }
    };
    Response::builder()
        .header("Content-Type", mime)
        .header("X-Content-Type-Options", "nosniff")
        .body(Cow::Borrowed(content))
        .unwrap()
}
fn send(web: &WebView, packet: Value) {
    let text = Value::String(packet.to_string());
    if web
        .evaluate_script(&format!("window.receive(JSON.parse({text}))"))
        .is_err()
    {
        eprintln!("CircuitCraft could not deliver the response");
    }
}
fn reply(web: &WebView, id: u64, result: io::Result<Value>) {
    let mut packet = result.unwrap_or_else(|e| json!({"status":"error","text":e.to_string()}));
    packet["id"] = json!(id);
    packet["event"] = json!("reply");
    send(web, packet)
}
impl Workbench {
    fn discard(&self, window: &Window) -> bool {
        if !self.dirty {
            return true;
        }
        let msg = if self.prefs["language"] == "en" {
            "Discard unsaved edits?"
        } else {
            "放弃尚未保存的修改？"
        };
        MessageDialog::new()
            .set_parent(window)
            .set_title("CircuitCraft")
            .set_description(msg)
            .set_buttons(MessageButtons::OkCancel)
            .show()
            == MessageDialogResult::Ok
    }
    fn cancel(&self) {
        if let Some(stop) = &self.active {
            stop.store(true, Ordering::Release)
        }
    }
    fn file(&self, window: &Window, action: &str, name: &str, text: &str) -> io::Result<Value> {
        let cancel = || Ok(json!({"status":"cancel"}));
        if self.active.is_some() || (self.snapshot.is_some() && action != "export") {
            return cancel();
        }
        if matches!(action, "example" | "open") {
            if !self.discard(window) {
                return cancel();
            }
            let path = if action == "example" {
                if !host::example(name) {
                    return Err(io::Error::other("Unknown example"));
                }
                self.root.join("examples").join(name)
            } else if let Some(p) = FileDialog::new()
                .set_parent(window)
                .add_filter("CircuitCraft", &["cir", "sp", "net", "json", "txt"])
                .pick_file()
            {
                p
            } else {
                return cancel();
            };
            if !path.is_file() {
                return Err(io::Error::other("Expected a regular file"));
            }
            let data = host::read(File::open(&path)?, 6 * MIB)?;
            return Ok(json!({"status":"ok","name":basename(&path),"text":data}));
        }
        let safe = basename(Path::new(name));
        let Some(path) = FileDialog::new()
            .set_parent(window)
            .set_file_name(safe)
            .save_file()
        else {
            return cancel();
        };
        host::write(&path, text)?;
        Ok(json!({"status":"ok","name":basename(&path)}))
    }
    fn handle(&mut self, window: &Window, web: &WebView, request: Value, flow: &mut ControlFlow) {
        let string = |key: &str| request[key].as_str().unwrap_or("");
        let action = string("action");
        let text = string("text");
        let name = string("name");
        let id = request["id"].as_u64().unwrap_or(0);
        match action {
            "ready" if !self.loaded => {
                self.loaded = true;
                if let Some(p) = &self.snapshot {
                    send(web, json!({"event":"snapshot","data":p}))
                } else {
                    send(web, json!({"event":"start"}))
                }
            }
            "preferences" => {
                if let Some(p) = serde_json::from_str(text)
                    .ok()
                    .as_ref()
                    .and_then(host::appearance)
                {
                    if self.snapshot.is_none()
                        && !self.smoke
                        && let Err(error) = host::write(&self.settings, &p.to_string())
                    {
                        eprintln!("{error}")
                    }
                    self.prefs = p;
                }
            }
            "dirty" if self.snapshot.is_none() => self.dirty = request["value"] == true,
            "focus" if self.active.is_none() => {
                if let Some(p) = &self.snapshot
                    && let Ok(answer) = host::focus(p, text, name)
                {
                    self.closing = true;
                    let mut stdout = io::stdout().lock();
                    if writeln!(stdout, "{answer}")
                        .and_then(|_| stdout.flush())
                        .is_ok()
                    {
                        *flow = ControlFlow::Exit
                    } else {
                        *flow = ControlFlow::ExitWithCode(2)
                    }
                }
            }
            "cancel" => self.cancel(),
            "run" => {
                if self.active.is_some() || (self.snapshot.is_some() && name != "spectrum") {
                    return reply(
                        web,
                        id,
                        Err(io::Error::other(
                            "求解器忙或输入只读 / Busy or read-only input",
                        )),
                    );
                }
                let stop = Arc::new(AtomicBool::new(false));
                self.active = Some(stop.clone());
                let cli = self.root.join("bin/circuitcraft.exe");
                let events = self.events.clone();
                thread::spawn(move || {
                    let result = host::run(&cli, &request, &stop);
                    let _ = events.send_event(Message::Done(id, result));
                });
            }
            "example" | "open" | "save" | "export" => {
                reply(web, id, self.file(window, action, name, text))
            }
            "verified" if self.smoke && self.active.is_none() => *flow = ControlFlow::Exit,
            _ => (),
        }
    }
}
fn basename(p: &Path) -> String {
    p.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .into_owned()
}

pub fn start() -> Result<(), Box<dyn std::error::Error>> {
    let args = env::args().skip(1).collect::<Vec<_>>();
    if args == ["--version"] {
        println!("CircuitCraft {}", host::VERSION);
        return Ok(());
    }
    let smoke = args == ["--self-test"];
    let snapshot = if args == ["--pcb-bridge"] {
        Some(host::snapshot(&host::read(io::stdin().lock(), 24 * MIB)?)?)
    } else if smoke || args.is_empty() {
        None
    } else {
        return Err("Unexpected arguments".into());
    };
    let root = env::current_exe()?
        .parent()
        .ok_or("Application path")?
        .to_owned();
    let data = PathBuf::from(env::var_os("LOCALAPPDATA").ok_or("Missing LOCALAPPDATA")?)
        .join("CircuitCraft");
    fs::create_dir_all(&data)?;
    let settings = data.join("appearance.json");
    let prefs = snapshot
        .as_ref()
        .and_then(host::appearance)
        .or_else(|| {
            let text = host::read(File::open(&settings).ok()?, 4096).ok()?;
            host::appearance(&serde_json::from_str(&text).ok()?)
        })
        .unwrap_or_else(|| json!({"language":"zh","theme":"system"}));
    let events = EventLoopBuilder::<Message>::with_user_event().build();
    let window = WindowBuilder::new()
        .with_title("CircuitCraft")
        .with_visible(!smoke)
        .with_inner_size(LogicalSize::new(1280., 800.))
        .with_min_inner_size(LogicalSize::new(960., 620.))
        .build(&events)?;
    let mut context = WebContext::new(Some(data.join("WebView")));
    let proxy = events.create_proxy();
    let mut view = WebViewBuilder::new_with_web_context(&mut context)
        .with_incognito(true)
        .with_devtools(false)
        .with_custom_protocol("craft".into(), |_, req| assets(req.uri().path()))
        .with_navigation_handler(|url| {
            matches!(
                url.as_str(),
                "http://craft.localhost/index.html" | "craft://localhost/index.html"
            )
        })
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_download_started_handler(|_, _| false)
        .with_initialization_script(format!("window.craftPreferences={prefs};"))
        .with_ipc_handler(move |req| {
            let _ = proxy.send_event(Message::Input(req.into_body()));
        })
        .with_url("craft://localhost/index.html");
    if smoke {
        // Only the packaged reset circuit can trigger success after JS verification and rendering.
        view=view.with_initialization_script(r#"document.addEventListener('DOMContentLoaded',()=>{
          const node=document.getElementById('view');
          const check=()=>{if(!node.hidden && document.getElementById('info').textContent.length){
            window.ipc.postMessage(JSON.stringify({action:'verified'}));
          }};
          new MutationObserver(check).observe(document.body,{attributes:true,childList:true,subtree:true});
          check();
        });"#);
        let timer = events.create_proxy();
        thread::spawn(move || {
            thread::sleep(std::time::Duration::from_secs(45));
            let _ = timer.send_event(Message::Timeout);
        });
    }
    let web = view.build(&window)?;
    let mut app = Workbench {
        root,
        settings,
        prefs,
        snapshot,
        active: None,
        loaded: false,
        dirty: false,
        closing: false,
        smoke,
        events: events.create_proxy(),
    };
    events.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } if !app.closing && app.discard(&window) => {
                app.closing = true;
                if app.active.is_some() {
                    app.cancel()
                } else {
                    *flow = ControlFlow::ExitWithCode(if smoke { 2 } else { 0 })
                }
            }
            Event::UserEvent(Message::Input(input)) if !app.closing => {
                if let Ok(req) = serde_json::from_str(&input) {
                    app.handle(&window, &web, req, flow)
                }
            }
            Event::UserEvent(Message::Done(id, result)) => {
                app.active = None;
                if app.closing {
                    *flow = ControlFlow::ExitWithCode(if smoke { 2 } else { 0 })
                } else {
                    reply(&web, id, result)
                }
            }
            Event::UserEvent(Message::Timeout) => {
                app.closing = true;
                if app.active.is_some() {
                    app.cancel()
                } else {
                    *flow = ControlFlow::ExitWithCode(2)
                }
            }
            _ => (),
        }
    })
}
