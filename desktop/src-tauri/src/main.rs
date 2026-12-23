#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")] // no console window next to the app

fn main() {
    neuro_lib::run();
}
