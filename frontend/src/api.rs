//! Client for the homelab backend. Shapes follow backend.md and frontend.md.

use std::collections::HashMap;
use std::time::Duration;

use serde::de::DeserializeOwned;
use serde::Deserialize;

#[derive(Deserialize, Clone, Debug)]
pub struct Machine {
    pub id: String,
    pub name: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub status: String,
    pub cpu_percent: Option<f64>,
    pub ram_used_mb: Option<f64>,
    pub ram_total_mb: Option<f64>,
    pub local_ip: Option<String>,
    pub tailscale_ip: Option<String>,
    pub description: String,
    pub notes: Vec<String>,
    pub actions: Vec<String>,
    pub warnings: HashMap<String, String>,
    pub problems: Vec<Problem>,
    pub ssh: Option<Ssh>,
    #[serde(default)]
    pub ssh_hint: Option<String>,
    /// Optional panels enabled for this machine, e.g. "docker".
    #[serde(default)]
    pub modules: Vec<String>,
}

#[derive(Deserialize, Clone, Debug)]
pub struct Problem {
    pub action: String,
    pub message: String,
}

#[derive(Deserialize, Clone, Debug)]
pub struct Ssh {
    pub user: String,
    pub port: u16,
}

#[derive(Deserialize, Clone, Debug)]
pub struct Container {
    pub id: String,
    pub name: String,
    pub image: String,
    pub state: String,
    pub running: bool,
}

/// Newest desktop app release, from the backend's /api/app/latest.
#[derive(Deserialize, Clone, Debug)]
pub struct AppRelease {
    pub version: Option<String>,
    pub download_url: Option<String>,
    #[serde(default)]
    pub notes: String,
}

#[derive(Deserialize, Clone, Debug)]
pub struct ActionReply {
    pub message: String,
}

#[derive(Deserialize, Clone, Debug)]
struct LogsReply {
    logs: String,
}

#[derive(Deserialize, Clone, Debug)]
pub struct PowerReply {
    pub message: String,
    pub timeout_seconds: Option<u64>,
    pub timeout_message: Option<String>,
}

#[derive(Deserialize, Clone, Debug)]
pub struct Notice {
    pub time: String,
    pub level: String,
    pub message: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct LogEntry {
    pub time: String,
    pub level: String,
    pub message: String,
}

#[derive(Clone)]
pub struct Client {
    http: reqwest::Client,
    base: String,
    token: String,
}

impl Client {
    pub fn new(base: &str, token: &str) -> Result<Self, String> {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(10))
            .build()
            .map_err(|e| e.to_string())?;
        Ok(Self {
            http,
            base: base.trim_end_matches('/').to_string(),
            token: token.to_string(),
        })
    }

    pub async fn machines(&self) -> Result<Vec<Machine>, String> {
        self.get("/api/machines").await
    }

    /// Notifications raised after `since` (ISO 8601 with offset), newest first.
    pub async fn notifications(&self, since: &str) -> Result<Vec<Notice>, String> {
        let resp = self
            .http
            .get(format!("{}/api/notifications", self.base))
            .bearer_auth(&self.token)
            .query(&[("since", since)])
            .send()
            .await
            .map_err(|e| format!("cannot reach backend: {e}"))?;
        decode(resp).await
    }

    /// Log entries written after `since` (ISO 8601 with offset), newest first.
    pub async fn logs(&self, since: &str) -> Result<Vec<LogEntry>, String> {
        let resp = self
            .http
            .get(format!("{}/api/logs", self.base))
            .bearer_auth(&self.token)
            .query(&[("limit", "1000"), ("since", since)])
            .send()
            .await
            .map_err(|e| format!("cannot reach backend: {e}"))?;
        decode(resp).await
    }

    pub async fn power(&self, id: &str, action: &str) -> Result<PowerReply, String> {
        let resp = self
            .http
            .post(format!("{}/api/machines/{id}/power", self.base))
            .bearer_auth(&self.token)
            .json(&serde_json::json!({ "action": action }))
            .send()
            .await
            .map_err(|e| format!("cannot reach backend: {e}"))?;
        decode(resp).await
    }

    pub async fn app_latest(&self) -> Result<AppRelease, String> {
        self.get("/api/app/latest").await
    }

    /// Containers of the Docker module on one machine, running and stopped.
    pub async fn containers(&self, id: &str) -> Result<Vec<Container>, String> {
        self.get(&format!("/api/machines/{id}/docker/containers")).await
    }

    /// start, stop or restart a container. Returns the backend's message.
    pub async fn container_action(&self, id: &str, container: &str, action: &str) -> Result<ActionReply, String> {
        let resp = self
            .http
            .post(format!("{}/api/machines/{id}/docker/containers/{container}/{action}", self.base))
            .bearer_auth(&self.token)
            .send()
            .await
            .map_err(|e| format!("cannot reach backend: {e}"))?;
        decode(resp).await
    }

    /// Last lines of a container's log, with timestamps.
    pub async fn container_logs(&self, id: &str, container: &str) -> Result<String, String> {
        let reply: LogsReply = self
            .get(&format!("/api/machines/{id}/docker/containers/{container}/logs?tail=300"))
            .await?;
        Ok(reply.logs)
    }

    async fn get<T: DeserializeOwned>(&self, path: &str) -> Result<T, String> {
        let resp = self
            .http
            .get(format!("{}{}", self.base, path))
            .bearer_auth(&self.token)
            .send()
            .await
            .map_err(|e| format!("cannot reach backend: {e}"))?;
        decode(resp).await
    }
}

/// Success bodies decode into T. Errors use {"ok": false, "message": "..."}.
async fn decode<T: DeserializeOwned>(resp: reqwest::Response) -> Result<T, String> {
    let status = resp.status();
    if status.is_success() {
        return resp.json::<T>().await.map_err(|e| format!("bad response: {e}"));
    }
    let body: serde_json::Value = resp.json().await.unwrap_or_default();
    Err(body
        .get("message")
        .and_then(|m| m.as_str())
        .map(String::from)
        .unwrap_or_else(|| format!("HTTP {status}")))
}
