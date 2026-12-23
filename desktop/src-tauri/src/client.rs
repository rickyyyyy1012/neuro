//! The app's own requests to the service. Never through a proxy: it is this PC.

use std::time::Duration;

use serde_json::Value;
use ureq::{Agent, Error, Timeout};

use crate::service_file::Token;

const HEALTH_TIMEOUT: Duration = Duration::from_secs(1);
const STATUS_TIMEOUT: Duration = Duration::from_secs(5);

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Health {
    Ok,
    /// It takes the connection, but does not answer in time: the service is busy, not gone.
    Busy,
    Gone,
}

pub fn health(host: &str, port: u16) -> Health {
    let answer = agent(HEALTH_TIMEOUT).get(format!("http://{host}:{port}/health")).call();
    match answer.map(|mut response| response.body_mut().read_to_string()) {
        Ok(Ok(body)) if is_ok(&body) => Health::Ok,
        Err(Error::Timeout(Timeout::Connect | Timeout::Resolve)) => Health::Gone,
        Err(Error::Timeout(_)) | Ok(Err(Error::Timeout(_))) => Health::Busy,
        _ => Health::Gone, // refused, or something else listens there
    }
}

fn is_ok(body: &str) -> bool {
    serde_json::from_str::<Value>(body).is_ok_and(|health| health["ok"] == true)
}

/// `GET /status`, or `None` if there is no usable answer.
pub fn status(host: &str, port: u16, token: &Token) -> Option<Value> {
    let mut response = agent(STATUS_TIMEOUT)
        .get(format!("http://{host}:{port}/status"))
        .header("Authorization", format!("Bearer {}", token.reveal()))
        .call()
        .ok()?;
    serde_json::from_str(&response.body_mut().read_to_string().ok()?).ok()
}

fn agent(timeout: Duration) -> Agent {
    Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .max_idle_connections(0)
        .timeout_connect(Some(timeout))
        .timeout_recv_response(Some(timeout))
        .timeout_recv_body(Some(timeout))
        .build()
        .new_agent()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::{TcpListener, TcpStream};

    /// A server for one request. It gives back what it was asked.
    fn answer(reply: &'static str) -> (u16, std::thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let mut stream: TcpStream = listener.accept().unwrap().0;
            let mut request = [0; 4096];
            let length = stream.read(&mut request).unwrap();
            stream.write_all(reply.as_bytes()).unwrap();
            String::from_utf8_lossy(&request[..length]).into_owned()
        });
        (port, server)
    }

    #[test]
    fn healthy_or_something_else() {
        let (port, _server) = answer("HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{\"ok\": true}");
        assert_eq!(health("127.0.0.1", port), Health::Ok);
        let (port, _server) = answer("HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello");
        assert_eq!(health("127.0.0.1", port), Health::Gone);
        let (port, _server) = answer("HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n");
        assert_eq!(health("127.0.0.1", port), Health::Gone);
    }

    #[test]
    fn nobody_there_or_no_answer_yet() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        assert_eq!(health("127.0.0.1", port), Health::Busy);
        drop(listener);
        assert_eq!(health("127.0.0.1", port), Health::Gone);
    }

    #[test]
    fn the_token_is_sent_as_a_header() {
        let (port, server) = answer("HTTP/1.1 200 OK\r\nContent-Length: 15\r\n\r\n{\"ok_count\": 4}");
        assert_eq!(status("127.0.0.1", port, &Token::from("secret")).unwrap()["ok_count"], 4);
        let request = server.join().unwrap();
        assert!(request.starts_with("GET /status HTTP/1.1\r\n"), "{request}");
        assert!(request.to_lowercase().contains("authorization: bearer secret\r\n"), "{request}");
    }
}
