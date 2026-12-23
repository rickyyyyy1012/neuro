//! What the app needs from `config.toml`. The defaults are those of `core/config.py`.

use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

use toml::{Table, Value};

#[derive(Clone, Debug, PartialEq)]
pub struct Config {
    pub memory_dir: PathBuf,
    pub logs_dir: PathBuf,
    pub host: String,
    pub port: u16,
    pub brain_enabled: bool,
}

impl Config {
    /// The error is a text for the user. No file means the defaults, like in the service.
    pub fn load(root: &Path) -> Result<Self, String> {
        match fs::read_to_string(root.join("config.toml")) {
            Ok(text) => Self::parse(root, &text),
            Err(error) if error.kind() == ErrorKind::NotFound => Self::parse(root, ""),
            Err(error) => Err(format!("config.toml cannot be read: {error}")),
        }
    }

    fn parse(root: &Path, text: &str) -> Result<Self, String> {
        // Only the message: the whole error quotes the line, and there are private ids in the file.
        let table: Table = text.parse().map_err(|error: toml::de::Error| {
            let line = error.span().map_or(1, |span| text[..span.start].matches('\n').count() + 1);
            format!("config.toml is damaged in line {line}: {}", error.message())
        })?;
        let get = |section: &str, key: &str| table.get(section)?.get(key);
        let text_of = |section, key, default: &str| get(section, key).and_then(Value::as_str).unwrap_or(default).to_owned();
        Ok(Self {
            memory_dir: root.join(text_of("paths", "memory_dir", "memory")),
            logs_dir: root.join(text_of("paths", "logs_dir", "logs")),
            host: text_of("service", "host", "127.0.0.1"),
            port: get("service", "port")
                .and_then(Value::as_integer)
                .and_then(|port| u16::try_from(port).ok())
                .unwrap_or(8765),
            brain_enabled: get("brain_ui", "enabled").and_then(Value::as_bool).unwrap_or(true),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;

    #[test]
    fn a_missing_file_means_the_defaults() {
        let temp = TempDir::new();
        let config = Config::load(temp.path()).unwrap();
        assert_eq!(config.memory_dir, temp.path().join("memory"));
        assert_eq!(config.logs_dir, temp.path().join("logs"));
        assert_eq!((config.host.as_str(), config.port, config.brain_enabled), ("127.0.0.1", 8765, true));
    }

    #[test]
    fn values_of_the_file_win_and_a_folder_can_be_anywhere() {
        let temp = TempDir::new();
        let elsewhere = temp.path().join("elsewhere");
        let text = format!(
            "[paths]\nmemory_dir = '{}'\nlogs_dir = \"my logs\"\n[service]\nhost = \"localhost\"\nport = 8903\n\
             [brain_ui]\nenabled = false\n[discord]\nguild_id = 0\n",
            elsewhere.display()
        );
        fs::write(temp.path().join("config.toml"), text).unwrap();
        let config = Config::load(temp.path()).unwrap();
        assert_eq!(config.memory_dir, elsewhere);
        assert_eq!(config.logs_dir, temp.path().join("my logs"));
        assert_eq!((config.host.as_str(), config.port, config.brain_enabled), ("localhost", 8903, false));
    }

    #[test]
    fn values_of_the_wrong_type_are_ignored() {
        let text = "service = 3\n[paths]\nmemory_dir = 7\n[brain_ui]\nenabled = \"no\"\n";
        assert_eq!(Config::parse(Path::new("r"), text), Config::parse(Path::new("r"), ""));
        let too_large = Config::parse(Path::new("r"), "[service]\nport = 99999\n").unwrap();
        assert_eq!(too_large.port, 8765);
    }

    #[test]
    fn a_damaged_file_is_a_problem_that_does_not_quote_it() {
        let problem = Config::parse(Path::new("r"), "[discord]\nguild_id = 123456 789\n").unwrap_err();
        assert!(problem.starts_with("config.toml is damaged in line 2: "), "{problem}");
        assert!(!problem.contains("123456"), "{problem}");
    }
}
