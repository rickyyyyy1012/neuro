//! `memory/service.json`: where the running service listens, and its access token. It is written new at each start.

use std::fmt;
use std::fs;
use std::path::Path;

use serde::Serialize;
use serde_json::Value;

const NAME: &str = "service.json";

/// The access token. It can be sent, but it does not get into a log by accident.
#[derive(Clone, Default, PartialEq, Eq, Serialize)]
#[serde(transparent)]
pub struct Token(String);

impl Token {
    pub fn reveal(&self) -> &str {
        &self.0
    }
}

#[cfg(test)]
impl From<&str> for Token {
    fn from(token: &str) -> Self {
        Self(token.to_owned())
    }
}

impl fmt::Debug for Token {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("***")
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct ServiceFile {
    pub port: u16,
    pub token: Token,
}

impl ServiceFile {
    /// `None` if there is no usable file. One that was left behind by a killed service looks like any other.
    pub fn read(memory_dir: &Path) -> Option<Self> {
        Self::parse(&fs::read(memory_dir.join(NAME)).ok()?)
    }

    fn parse(json: &[u8]) -> Option<Self> {
        let data: Value = serde_json::from_slice(json).ok()?;
        let port = match data.get("port")? {
            Value::String(text) => text.trim().parse().ok()?,
            number => u16::try_from(number.as_u64()?).ok()?,
        };
        let token = data.get("token")?.as_str().filter(|token| !token.is_empty())?;
        (port > 0).then(|| Self { port, token: Token(token.to_owned()) })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::TempDir;

    #[test]
    fn port_and_token_are_read() {
        let temp = TempDir::new();
        fs::write(temp.path().join(NAME), r#"{"port": 8903, "token": "secret", "pid": 12}"#).unwrap();
        let file = ServiceFile::read(temp.path()).unwrap();
        assert_eq!((file.port, file.token.reveal()), (8903, "secret"));
    }

    #[test]
    fn anything_else_is_no_file() {
        assert_eq!(ServiceFile::read(Path::new("no such folder")), None);
        let damaged: [&[u8]; 12] = [
            b"",
            b"{\"port\": 8903, \"tok",
            b"\xff\xfe",
            b"[]",
            b"7",
            br#"{"token": "secret"}"#,
            br#"{"port": 8903}"#,
            br#"{"port": 8903, "token": ""}"#,
            br#"{"port": 8903, "token": 5}"#,
            br#"{"port": "many", "token": "secret"}"#,
            br#"{"port": 70000, "token": "secret"}"#,
            br#"{"port": null, "token": "secret"}"#,
        ];
        for json in damaged {
            assert_eq!(ServiceFile::parse(json), None, "{}", String::from_utf8_lossy(json));
        }
    }

    #[test]
    fn the_token_is_not_printed() {
        let file = ServiceFile::parse(br#"{"port": 8903, "token": "secret"}"#).unwrap();
        assert_eq!(format!("{file:?}"), "ServiceFile { port: 8903, token: *** }");
        assert_eq!(format!("{:?}", file.token), "***");
        assert_eq!(serde_json::to_string(&file.token).unwrap(), "\"secret\""); // for our page
    }
}
