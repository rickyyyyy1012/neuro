/// With this list a command needs a permission (`capabilities/default.json`), so only our own page can call it.
const COMMANDS: &[&str] = &["service_info", "restart_service", "restart_bot", "log_tail", "brain_show", "brain_hide"];

fn main() {
    let manifest = tauri_build::AppManifest::new().commands(COMMANDS);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(manifest)).expect("the Tauri build failed");
}
