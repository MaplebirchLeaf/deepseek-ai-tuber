//! Small bounded loopback JSON API. It serves no files, secrets, or arbitrary URLs.
use serde_json::{Value, json};
use std::io::{Read, Write};
use std::net::{Shutdown, TcpStream};
use std::time::{Duration, Instant};

const MAX_HEADER: usize = 65536;
const MAX_BODY: usize = 65536;
#[derive(Debug)]
pub struct Request {
    pub method: String,
    pub path: String,
    pub body: Value,
}
#[derive(Debug)]
pub struct AllowedOrigin {
    value: String,
    readonly: bool,
}
pub struct Response {
    pub status: u16,
    pub body: Value,
}
impl Response {
    pub fn ok(data: Value) -> Self {
        Self {
            status: 200,
            body: json!({"code":200,"data":data}),
        }
    }
    pub fn error(status: u16, code: &str) -> Self {
        Self {
            status,
            body: json!({"code":status,"message":code}),
        }
    }
}

fn read_part(stream: &mut TcpStream, bytes: &mut Vec<u8>, deadline: Instant) -> Result<(), u16> {
    let remaining = deadline
        .checked_duration_since(Instant::now())
        .ok_or(408u16)?;
    stream
        .set_read_timeout(Some(remaining))
        .map_err(|_| 408u16)?;
    let mut chunk = [0u8; 4096];
    let count = stream.read(&mut chunk).map_err(|_| 408u16)?;
    if count == 0 {
        return Err(400);
    }
    bytes.extend_from_slice(&chunk[..count]);
    Ok(())
}

pub fn read_request(
    stream: &mut TcpStream,
    port: u16,
    origins: &[String],
    stage_origin: &str,
) -> Result<(Request, Option<AllowedOrigin>), u16> {
    if !stream.peer_addr().map_err(|_| 403u16)?.ip().is_loopback() {
        return Err(403);
    }
    let deadline = Instant::now() + Duration::from_secs(2);
    let mut raw = Vec::new();
    let end = loop {
        if let Some(end) = raw.windows(4).position(|part| part == b"\r\n\r\n") {
            break end + 4;
        }
        if raw.len() > MAX_HEADER {
            return Err(431);
        }
        read_part(stream, &mut raw, deadline)?;
    };
    if end > MAX_HEADER {
        return Err(431);
    }
    let mut headers = [httparse::EMPTY_HEADER; 64];
    let mut parsed = httparse::Request::new(&mut headers);
    if !matches!(parsed.parse(&raw[..end]), Ok(httparse::Status::Complete(_))) {
        return Err(400);
    }
    let method = parsed.method.ok_or(400u16)?.to_string();
    let path = parsed.path.ok_or(400u16)?.to_string();
    if !path.starts_with('/') || path.contains(['#', '%', '?']) {
        return Err(404);
    }
    let mut origin = None;
    let mut length = None;
    let mut host = None;
    let mut preflight_method = None;
    for header in parsed.headers.iter() {
        let value = std::str::from_utf8(header.value)
            .map_err(|_| 400u16)?
            .trim();
        if header.name.eq_ignore_ascii_case("origin") {
            if origin.is_some() {
                return Err(403);
            }
            origin = Some(value.to_string());
        } else if header
            .name
            .eq_ignore_ascii_case("access-control-request-method")
        {
            if preflight_method.is_some() {
                return Err(400);
            }
            preflight_method = Some(value.to_string());
        } else if header.name.eq_ignore_ascii_case("host") {
            if host.is_some() {
                return Err(400);
            }
            host = Some(value.to_string());
        } else if header.name.eq_ignore_ascii_case("content-length") {
            if length.is_some() || value.is_empty() || !value.bytes().all(|c| c.is_ascii_digit()) {
                return Err(400);
            }
            length = Some(value.parse::<usize>().map_err(|_| 413u16)?);
        } else if header.name.eq_ignore_ascii_case("transfer-encoding") {
            return Err(400);
        }
    }
    let host = host.ok_or(400u16)?;
    if host != format!("127.0.0.1:{port}") && host != format!("localhost:{port}") {
        return Err(403);
    }
    let origin = match origin {
        Some(value) if value == stage_origin => {
            let read = method == "GET"
                || (method == "OPTIONS" && preflight_method.as_deref() == Some("GET"));
            if !matches!(path.as_str(), "/music/status" | "/broadcast/status") || !read {
                return Err(403);
            }
            Some(AllowedOrigin {
                value,
                readonly: true,
            })
        }
        Some(value) if origins.iter().any(|allowed| allowed == &value) => Some(AllowedOrigin {
            value,
            readonly: false,
        }),
        Some(_) => return Err(403),
        None => None,
    };
    if !matches!(method.as_str(), "GET" | "POST" | "OPTIONS") {
        return Err(405);
    }
    let length = length.unwrap_or(0);
    if length > MAX_BODY {
        return Err(413);
    }
    if method != "POST" && length > 0 {
        return Err(400);
    }
    let deadline = Instant::now() + Duration::from_secs(2);
    while raw.len() < end + length {
        read_part(stream, &mut raw, deadline)?;
    }
    if raw.len() != end + length {
        return Err(400);
    }
    let body = if length == 0 {
        Value::Null
    } else {
        serde_json::from_slice(&raw[end..]).map_err(|_| 422u16)?
    };
    Ok((Request { method, path, body }, origin))
}

pub fn write_response(stream: &mut TcpStream, response: Response, origin: Option<&AllowedOrigin>) {
    let raw = serde_json::to_vec(&response.body)
        .unwrap_or_else(|_| br#"{"code":500,"message":"response_failed"}"#.to_vec());
    let reason = match response.status {
        200 => "OK",
        400 => "Bad Request",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        409 => "Conflict",
        413 => "Content Too Large",
        422 => "Unprocessable Content",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        503 => "Service Unavailable",
        _ => "Error",
    };
    let cors=origin.map(|v| {
        let methods = if v.readonly { "GET, OPTIONS" } else { "GET, POST, OPTIONS" };
        format!("Access-Control-Allow-Origin: {}\r\nAccess-Control-Allow-Methods: {methods}\r\nAccess-Control-Allow-Headers: Content-Type\r\n", v.value)
    }).unwrap_or_default();
    let headers = format!(
        "HTTP/1.1 {} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n{cors}\r\n",
        response.status,
        raw.len()
    );
    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
    if stream.write_all(headers.as_bytes()).is_ok() {
        let _ = stream.write_all(&raw);
    }
    let _ = stream.shutdown(Shutdown::Write);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::thread;

    fn parse(build: impl FnOnce(u16) -> Vec<u8>) -> Result<(Request, Option<AllowedOrigin>), u16> {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        client.write_all(&build(port)).unwrap();
        read_request(
            &mut stream,
            port,
            &["http://127.0.0.1:8081".into()],
            "http://127.0.0.1:12345",
        )
    }
    fn post(port: u16, body: &[u8]) -> Vec<u8> {
        let mut bytes = format!(
            "POST /send HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: {}\r\n\r\n",
            body.len()
        )
        .into_bytes();
        bytes.extend_from_slice(body);
        bytes
    }

    fn stage_request(
        method: &str,
        path: &str,
        preflight: &str,
    ) -> Result<(Request, Option<AllowedOrigin>), u16> {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        write!(client, "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:12345\r\n{preflight}\r\n").unwrap();
        read_request(
            &mut stream,
            port,
            &["http://127.0.0.1:8081".into()],
            "http://127.0.0.1:12345",
        )
    }

    #[test]
    fn stage_origin_is_limited_to_reading_public_music_and_broadcast_status() {
        assert!(stage_request("GET", "/music/status", "").is_ok());
        assert!(stage_request("GET", "/broadcast/status", "").is_ok());
        assert!(
            stage_request(
                "OPTIONS",
                "/broadcast/status",
                "Access-Control-Request-Method: GET\r\n"
            )
            .is_ok()
        );
        for (method, path, headers) in [
            ("POST", "/broadcast/status", ""),
            ("GET", "/broadcast/events", ""),
            (
                "OPTIONS",
                "/broadcast/status",
                "Access-Control-Request-Method: POST\r\n",
            ),
            ("POST", "/music/status", ""),
            ("POST", "/runtime/control", ""),
            ("GET", "/runtime/status", ""),
            ("GET", "/game/status", ""),
            ("OPTIONS", "/music/status", ""),
            (
                "OPTIONS",
                "/music/status",
                "Access-Control-Request-Method: POST\r\n",
            ),
            (
                "OPTIONS",
                "/music/status",
                "Access-Control-Request-Method: get\r\n",
            ),
            (
                "OPTIONS",
                "/runtime/control",
                "Access-Control-Request-Method: GET\r\n",
            ),
        ] {
            assert_eq!(
                stage_request(method, path, headers).err(),
                Some(403),
                "{method} {path}"
            );
        }
        assert!(
            stage_request(
                "OPTIONS",
                "/music/status",
                "Access-Control-Request-Method: GET\r\n"
            )
            .is_ok()
        );
    }

    #[test]
    fn stage_response_advertises_readonly_cors_instead_of_operator_methods() {
        let (_, origin) = stage_request("GET", "/music/status", "").unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        let server = thread::spawn(move || {
            write_response(&mut stream, Response::ok(json!({})), origin.as_ref())
        });
        client
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let mut raw = String::new();
        client.read_to_string(&mut raw).unwrap();
        server.join().unwrap();
        assert!(raw.contains("Access-Control-Allow-Origin: http://127.0.0.1:12345\r\n"));
        assert!(raw.contains("Access-Control-Allow-Methods: GET, OPTIONS\r\n"));
        assert!(!raw.contains("GET, POST"));
        assert_eq!(
            stage_request(
                "OPTIONS",
                "/music/status",
                "Access-Control-Request-Method: GET\r\nAccess-Control-Request-Method: POST\r\n"
            )
            .err(),
            Some(400)
        );
    }

    #[test]
    fn local_requests_preserve_json_unicode_and_an_explicit_allowed_origin() {
        let (request, origin) = parse(|port| {
            let body = br#"{"content":"\u767d\u7c73\u996d"}"#;
            let mut raw = format!("POST /send HTTP/1.1\r\nHost: localhost:{port}\r\nOrigin: http://127.0.0.1:8081\r\nContent-Length: {}\r\n\r\n",body.len()).into_bytes();
            raw.extend(body);
            raw
        }).unwrap();
        assert_eq!(request.method, "POST");
        assert_eq!(request.path, "/send");
        assert_eq!(request.body["content"], "白米饭");
        assert_eq!(
            origin.as_ref().map(|origin| origin.value.as_str()),
            Some("http://127.0.0.1:8081")
        );
        let (request, origin) = parse(|port| {
            format!("GET /runtime/status HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n").into_bytes()
        })
        .unwrap();
        assert!(request.body.is_null());
        assert!(origin.is_none());
    }

    #[test]
    fn browser_origin_and_host_do_not_accept_foreign_null_or_duplicate_values() {
        for origin in [
            "http://example.test",
            "null",
            "http://127.0.0.1:8081.example.test",
        ] {
            assert_eq!(parse(|port|format!("GET /runtime/status HTTP/1.1\r\nHost: localhost:{port}\r\nOrigin: {origin}\r\n\r\n").into_bytes()).err(),Some(403));
        }
        assert_eq!(parse(|port|format!("GET /runtime/status HTTP/1.1\r\nHost: localhost:{port}\r\nOrigin: http://127.0.0.1:8081\r\nOrigin: http://127.0.0.1:8081\r\n\r\n").into_bytes()).err(),Some(403));
        assert_eq!(
            parse(|_| b"GET /runtime/status HTTP/1.1\r\nHost: external.test:8082\r\n\r\n".to_vec())
                .err(),
            Some(403)
        );
        assert_eq!(parse(|port|format!("GET /runtime/status HTTP/1.1\r\nHost: localhost:{port}\r\nHost: localhost:{port}\r\n\r\n").into_bytes()).err(),Some(400));
    }

    #[test]
    fn http_11_requires_a_host_header_instead_of_bypassing_the_host_check() {
        assert_eq!(
            parse(|_| b"GET /runtime/status HTTP/1.1\r\n\r\n".to_vec()).err(),
            Some(400)
        );
    }

    #[test]
    fn lengths_transfer_encoding_and_method_framing_are_unambiguous() {
        for headers in [
            "Content-Length: 0\r\nContent-Length: 0\r\n",
            "Content-Length: +1\r\n",
            "Content-Length: 1,1\r\n",
            "Transfer-Encoding: chunked\r\n",
            "Content-Length: 0\r\nTransfer-Encoding: identity\r\n",
        ] {
            assert_eq!(
                parse(|port| format!(
                    "POST /send HTTP/1.1\r\nHost: localhost:{port}\r\n{headers}\r\n"
                )
                .into_bytes())
                .err(),
                Some(400)
            );
        }
        assert_eq!(parse(|port|format!("GET /runtime/status HTTP/1.1\r\nHost: localhost:{port}\r\nContent-Length: 1\r\n\r\nx").into_bytes()).err(),Some(400));
        assert_eq!(parse(|port|format!("POST /send HTTP/1.1\r\nHost: localhost:{port}\r\nContent-Length: 99999999999999999999999999999\r\n\r\n").into_bytes()).err(),Some(413));
    }

    #[test]
    fn byte_limits_accept_64_kib_and_reject_the_next_byte_without_requiring_a_tcp_error_response() {
        for extra in [0, 1] {
            let header = parse(|port| {
                let mut raw =
                    format!("GET /runtime/status HTTP/1.1\r\nHost: localhost:{port}\r\nX-Fill: ")
                        .into_bytes();
                raw.resize(65536 + extra - 4, b'a');
                raw.extend(b"\r\n\r\n");
                raw
            });
            if extra == 0 {
                assert!(header.is_ok());
            } else {
                assert_eq!(header.err(), Some(431));
            }
            let body = parse(|port| {
                let mut body = b"{\"x\":\"".to_vec();
                body.resize(65536 + extra - 2, b'a');
                body.extend(b"\"}");
                post(port, &body)
            });
            if extra == 0 {
                assert!(body.is_ok());
            } else {
                assert_eq!(body.err(), Some(413));
            }
        }
    }

    #[test]
    fn invalid_json_methods_paths_and_header_encoding_never_reach_routes() {
        for body in [
            b"{".as_slice(),
            b"\xff".as_slice(),
            br#"{"x":NaN}"#.as_slice(),
        ] {
            assert_eq!(parse(|port| post(port, body)).err(), Some(422));
        }
        for method in ["HEAD", "DELETE", "PUT"] {
            assert_eq!(
                parse(
                    |port| format!("{method} /send HTTP/1.1\r\nHost: localhost:{port}\r\n\r\n")
                        .into_bytes()
                )
                .err(),
                Some(405)
            );
        }
        for path in [
            "http://example.test/send",
            "/send?query=1",
            "/send%2f",
            "/send#part",
        ] {
            assert_eq!(
                parse(
                    |port| format!("GET {path} HTTP/1.1\r\nHost: localhost:{port}\r\n\r\n")
                        .into_bytes()
                )
                .err(),
                Some(404)
            );
        }
        assert_eq!(
            parse(|port| {
                let mut raw =
                    format!("GET /send HTTP/1.1\r\nHost: localhost:{port}\r\nX-Bad: ").into_bytes();
                raw.extend(b"\xff\r\n\r\n");
                raw
            })
            .err(),
            Some(400)
        );
    }

    #[test]
    fn a_partial_body_reaches_eof_as_a_rejection_not_a_valid_shortened_json_value() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        client.write_all(format!("POST /send HTTP/1.1\r\nHost: localhost:{port}\r\nContent-Length: 100\r\n\r\n{{}}").as_bytes()).unwrap();
        client.shutdown(Shutdown::Write).unwrap();
        assert_eq!(
            read_request(&mut stream, port, &[], "http://127.0.0.1:12345").err(),
            Some(400)
        );
    }

    #[test]
    fn trickled_input_does_not_extend_the_absolute_read_deadline() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        let writer = thread::spawn(move || {
            for _ in 0..8 {
                thread::sleep(Duration::from_millis(20));
                if client.write_all(b"G").is_err() {
                    break;
                }
            }
        });
        let started = Instant::now();
        let deadline = started + Duration::from_millis(80);
        let mut bytes = Vec::new();
        let failure = loop {
            if let Err(status) = read_part(&mut stream, &mut bytes, deadline) {
                break status;
            }
        };
        assert_eq!(failure, 408);
        assert!(started.elapsed() < Duration::from_secs(2));
        drop(stream);
        writer.join().unwrap();
    }

    #[test]
    fn json_responses_have_byte_lengths_no_store_and_only_explicit_cors() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let mut client = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let mut stream = listener.accept().unwrap().0;
        let server = thread::spawn(move || {
            write_response(
                &mut stream,
                Response::ok(json!({"content":"白米饭"})),
                Some(&AllowedOrigin {
                    value: "http://127.0.0.1:8081".into(),
                    readonly: false,
                }),
            )
        });
        client
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let mut raw = Vec::new();
        client.read_to_end(&mut raw).unwrap();
        server.join().unwrap();
        let end = raw.windows(4).position(|part| part == b"\r\n\r\n").unwrap() + 4;
        let headers = std::str::from_utf8(&raw[..end]).unwrap();
        assert!(headers.starts_with("HTTP/1.1 200 OK\r\n"));
        assert!(headers.contains("Cache-Control: no-store\r\n"));
        assert!(headers.contains("X-Content-Type-Options: nosniff\r\n"));
        assert!(headers.contains("Access-Control-Allow-Origin: http://127.0.0.1:8081\r\n"));
        assert!(headers.contains("Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"));
        let length: usize = headers
            .lines()
            .find_map(|line| line.strip_prefix("Content-Length: "))
            .unwrap()
            .parse()
            .unwrap();
        assert_eq!(length, raw.len() - end);
        let body: Value = serde_json::from_slice(&raw[end..]).unwrap();
        assert_eq!(body, json!({"code":200,"data":{"content":"白米饭"}}));
    }
}
