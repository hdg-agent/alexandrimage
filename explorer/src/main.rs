//! Alexandrie explorer: a local web app to browse the generated images by room, series, prompt and
//! visual similarity.
//!
//! Reads `library/index.json` and, if present, `library/embeddings.f32` (CLIP vectors aligned with the
//! index, both written by `assetlib index`). Builds an in-memory inverted index over prompts and tags and
//! serves a single-page UI plus a JSON API on 127.0.0.1.
//!
//! Usage: alexandrie [--root <project dir>] [--port 7878]

use axum::{
    Json, Router,
    extract::{Path, Query, State},
    http::StatusCode,
    response::Html,
    routing::{get, post},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::PathBuf;
use std::sync::{Arc, RwLock};
use tower_http::services::ServeDir;

const PAGE: &str = include_str!("index.html");
const DIM: usize = 512;
const FACETS: [&str; 9] = [
    "type", "style", "theme", "palette", "colour", "lighting", "framing", "mood", "detail",
];

/// Rooms ("salles") group the asset types of the collection for browsing.
const SALLES: [(&str, &str, &[&str]); 6] = [
    (
        "affiches",
        "Affiches",
        &[
            "posters",
            "poster_advertising",
            "poster_decor",
            "poster_fashion",
            "poster_movie",
            "poster_travel",
            "poster_event",
            "poster_typographic",
            "poster_infographic",
            "poster_sports",
            "poster_food",
            "poster_minimal",
            "poster_retro_ad",
        ],
    ),
    (
        "oeuvres",
        "Œuvres",
        &[
            "art_prints",
            "abstract_art",
            "portraits",
            "still_life",
            "murals",
        ],
    ),
    (
        "mondes",
        "Mondes",
        &[
            "landscapes",
            "panoramas",
            "cityscapes",
            "concept_art",
            "scene_illustrations",
            "maps",
        ],
    ),
    (
        "couvertures",
        "Couvertures & récits",
        &["album_covers", "book_covers", "comic_panels", "postcards"],
    ),
    (
        "surfaces",
        "Fonds & matières",
        &[
            "backgrounds",
            "mobile_wallpapers",
            "banners_headers",
            "textures",
            "patterns",
            "decorative_diagrams",
        ],
    ),
    ("elements", "Éléments", &[]), // everything cut from grid sheets
];

#[derive(Deserialize, Clone)]
struct Asset {
    id: String,
    path: String,
    #[serde(rename = "type")]
    kind: String,
    style: Option<String>,
    theme: Option<String>,
    palette: Option<String>,
    subject: Option<String>,
    colour_family: Option<String>,
    #[serde(default)]
    colours: Vec<String>,
    #[serde(default)]
    flags: Vec<String>,
    status: String,
    #[serde(default)]
    near_duplicate: bool,
    #[serde(default)]
    derived: bool,
    #[serde(default)]
    full_frame: bool,
    width: Option<u32>,
    height: Option<u32>,
    #[serde(default)]
    scores: HashMap<String, Value>,
    #[serde(default)]
    prompt: String,
    #[serde(default)]
    created: String,
    sidecar: Option<String>,
    #[serde(default)]
    series: String,
    lighting: Option<String>,
    framing: Option<String>,
    mood: Option<String>,
    detail: Option<String>,
}

impl Asset {
    fn align(&self) -> f64 {
        self.scores
            .get("clip_alignment")
            .and_then(Value::as_f64)
            .unwrap_or(0.0)
    }
    fn field(&self, name: &str) -> &str {
        fn o(v: &Option<String>) -> &str {
            v.as_deref().unwrap_or("")
        }
        match name {
            "type" => &self.kind,
            "style" => o(&self.style),
            "theme" => o(&self.theme),
            "palette" => o(&self.palette),
            "colour" => o(&self.colour_family),
            "lighting" => o(&self.lighting),
            "framing" => o(&self.framing),
            "mood" => o(&self.mood),
            "detail" => o(&self.detail),
            _ => "",
        }
    }
    fn salle(&self) -> &'static str {
        if !self.full_frame {
            return "elements";
        }
        SALLES
            .iter()
            .find(|(_, _, t)| t.contains(&self.kind.as_str()))
            .map_or("mondes", |s| s.0)
    }
    fn visible(&self) -> bool {
        self.status != "rejected" && !self.derived
    }
}

struct Library {
    assets: Vec<Asset>,
    index: BTreeMap<String, Vec<u32>>,
    emb: Vec<f32>, // n * DIM, zero rows when missing
    series: HashMap<String, Vec<u32>>,
}

fn tokenize(s: &str) -> Vec<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|t| t.chars().count() > 1)
        .map(str::to_owned)
        .collect()
}

fn intersect(a: Vec<u32>, b: &[u32]) -> Vec<u32> {
    let (mut i, mut j, mut out) = (0, 0, Vec::with_capacity(a.len().min(b.len())));
    while i < a.len() && j < b.len() {
        match a[i].cmp(&b[j]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                out.push(a[i]);
                i += 1;
                j += 1;
            }
        }
    }
    out
}

impl Library {
    fn load(root: &std::path::Path) -> Result<Self, String> {
        let p = root.join("library/index.json");
        let raw = std::fs::read_to_string(&p).map_err(|e| format!("{}: {e}", p.display()))?;
        let assets: Vec<Asset> =
            serde_json::from_str(&raw).map_err(|e| format!("index.json: {e}"))?;
        let mut index: BTreeMap<String, Vec<u32>> = BTreeMap::new();
        let mut series: HashMap<String, Vec<u32>> = HashMap::new();
        for (i, a) in assets.iter().enumerate() {
            let text = [
                a.prompt.as_str(),
                &a.kind.replace('_', " "),
                &a.field("style").replace('_', " "),
                &a.field("theme").replace('_', " "),
                a.field("palette"),
                a.subject.as_deref().unwrap_or(""),
                a.field("colour"),
                &a.flags.join(" "),
            ]
            .join(" ");
            let toks: HashSet<String> = tokenize(&text).into_iter().collect();
            for t in toks {
                index.entry(t).or_default().push(i as u32);
            }
            if a.visible() && !a.series.is_empty() {
                series.entry(a.series.clone()).or_default().push(i as u32);
            }
        }
        let mut emb = vec![0f32; assets.len() * DIM];
        if let Ok(bytes) = std::fs::read(root.join("library/embeddings.f32")) {
            if bytes.len() == emb.len() * 4 {
                for (k, c) in bytes.as_chunks::<4>().0.iter().enumerate() {
                    emb[k] = f32::from_le_bytes(*c);
                }
            } else {
                eprintln!(
                    "embeddings.f32 size mismatch: similarity disabled (run `assetlib index`)"
                );
            }
        }
        Ok(Self {
            assets,
            index,
            emb,
            series,
        })
    }

    fn docs_for_prefix(&self, prefix: &str) -> Vec<u32> {
        let mut out: Vec<u32> = Vec::new();
        for (_, ids) in self
            .index
            .range(prefix.to_owned()..)
            .take_while(|(k, _)| k.starts_with(prefix))
        {
            out.extend_from_slice(ids);
        }
        out.sort_unstable();
        out.dedup();
        out
    }

    fn vec(&self, i: usize) -> &[f32] {
        &self.emb[i * DIM..(i + 1) * DIM]
    }

    fn card(&self, i: u32) -> Card {
        let a = &self.assets[i as usize];
        Card {
            i,
            thumb: if a.full_frame && !a.derived {
                format!("/library/catalog/medium/{}.webp", a.id)
            } else {
                format!("/library/catalog/thumbs/{}.webp", a.id)
            },
            path: format!("/{}", a.path),
            w: a.width.unwrap_or(1),
            h: a.height.unwrap_or(1),
            kind: a.kind.clone(),
            style: a.field("style").to_owned(),
            subject: a.subject.clone().unwrap_or_default(),
            colour: a.colours.first().cloned().unwrap_or_default(),
            series_n: self.series.get(&a.series).map_or(1, Vec::len),
        }
    }
}

#[derive(Clone)]
struct AppState {
    lib: Arc<RwLock<Library>>,
    root: PathBuf,
    /// address of the CLIP text encoder (`assetlib textserver`)
    text_addr: String,
}

#[derive(Serialize)]
struct Card {
    i: u32,
    thumb: String,
    path: String,
    w: u32,
    h: u32,
    kind: String,
    style: String,
    subject: String,
    colour: String,
    series_n: usize,
}

#[derive(Deserialize, Default)]
struct SearchParams {
    q: Option<String>,
    salle: Option<String>,
    #[serde(rename = "type")]
    kind: Option<String>,
    style: Option<String>,
    theme: Option<String>,
    palette: Option<String>,
    colour: Option<String>,
    lighting: Option<String>,
    framing: Option<String>,
    mood: Option<String>,
    detail: Option<String>,
    sort: Option<String>, // new | old | align | random
    seed: Option<u64>,
    series: Option<u8>,   // 1 (default) = one image per series
    sem: Option<u8>,      // 1 = semantic search (CLIP text vector) instead of word matching
    nofacets: Option<u8>, // 1 = skip facet counts (infinite-scroll pages)
    offset: Option<usize>,
    limit: Option<usize>,
}

impl SearchParams {
    fn facet(&self, name: &str) -> Option<&str> {
        let v = match name {
            "type" => &self.kind,
            "style" => &self.style,
            "theme" => &self.theme,
            "palette" => &self.palette,
            "colour" => &self.colour,
            "lighting" => &self.lighting,
            "framing" => &self.framing,
            "mood" => &self.mood,
            "detail" => &self.detail,
            _ => &None,
        };
        v.as_deref().filter(|s| !s.is_empty())
    }
}

fn urlencode(s: &str) -> String {
    s.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                (b as char).to_string()
            }
            _ => format!("%{b:02X}"),
        })
        .collect()
}

/// Ask the local CLIP text encoder (`assetlib textserver`, port 7879) for the query vector.
async fn text_vector(addr: &str, q: &str) -> Option<Vec<f32>> {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let fut = async {
        let mut sock = tokio::net::TcpStream::connect(addr).await.ok()?;
        let req = format!(
            "GET /encode?q={} HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n",
            urlencode(q)
        );
        sock.write_all(req.as_bytes()).await.ok()?;
        let mut buf = Vec::new();
        sock.read_to_end(&mut buf).await.ok()?;
        let text = String::from_utf8_lossy(&buf);
        let (head, body) = text.split_once("\r\n\r\n")?;
        if !head.starts_with("HTTP/1.0 200") && !head.starts_with("HTTP/1.1 200") {
            return None;
        }
        let v: Vec<f32> = serde_json::from_str(body).ok()?;
        (v.len() == DIM).then_some(v)
    };
    tokio::time::timeout(std::time::Duration::from_secs(5), fut)
        .await
        .ok()
        .flatten()
}

fn shuffle(v: &mut [u32], seed: u64) {
    let mut s = seed.max(1);
    for i in (1..v.len()).rev() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        v.swap(i, (s % (i as u64 + 1)) as usize);
    }
}

async fn search(State(st): State<AppState>, Query(p): Query<SearchParams>) -> Json<Value> {
    let qtext = p.q.as_deref().unwrap_or("").trim().to_owned();
    let qvec = if p.sem == Some(1) && !qtext.is_empty() {
        text_vector(&st.text_addr, &qtext).await
    } else {
        None
    };
    let semantic = qvec.is_some();
    let lib = st.lib.read().expect("library lock");
    let a = &lib.assets;

    let mut cand: Option<Vec<u32>> = None;
    let words = if semantic {
        Vec::new()
    } else {
        tokenize(&qtext)
    };
    for t in words {
        let docs = lib.docs_for_prefix(&t);
        cand = Some(match cand {
            None => docs,
            Some(prev) => intersect(prev, &docs),
        });
    }
    // no room selected = all full-frame rooms (the collection's focus); "all" includes the cut-out elements
    let salle_raw = p.salle.as_deref().unwrap_or("");
    let salle = Some(salle_raw).filter(|s| !s.is_empty() && *s != "all");
    let full_only = salle_raw.is_empty();
    let visible: Vec<u32> = cand
        .unwrap_or_else(|| (0..a.len() as u32).collect())
        .into_iter()
        .filter(|&i| {
            let x = &a[i as usize];
            x.visible()
                && !x.near_duplicate
                && salle.is_none_or(|s| x.salle() == s)
                && (!full_only || x.full_frame)
        })
        .collect();

    let passes = |x: &Asset, skip: &str| {
        FACETS
            .iter()
            .all(|f| *f == skip || p.facet(f).is_none_or(|v| x.field(f) == v))
    };
    let mut facets = serde_json::Map::new();
    for f in FACETS.iter().copied().filter(|_| p.nofacets != Some(1)) {
        let mut c: HashMap<&str, usize> = HashMap::new();
        for &i in &visible {
            let x = &a[i as usize];
            if passes(x, f) && !x.field(f).is_empty() {
                *c.entry(x.field(f)).or_default() += 1;
            }
        }
        let mut v: Vec<(&str, usize)> = c.into_iter().collect();
        v.sort_by(|x, y| y.1.cmp(&x.1).then(x.0.cmp(y.0)));
        facets.insert(f.to_owned(), json!(v));
    }
    let mut res: Vec<u32> = visible
        .into_iter()
        .filter(|&i| passes(&a[i as usize], ""))
        .collect();
    let images = res.len();

    let mut scores: HashMap<u32, f32> = HashMap::new();
    if let Some(q) = &qvec {
        res.retain(|&i| lib.vec(i as usize).iter().any(|v| *v != 0.0));
        for &i in &res {
            scores.insert(
                i,
                lib.vec(i as usize).iter().zip(q).map(|(x, y)| x * y).sum(),
            );
        }
        res.sort_by(|x, y| scores[y].total_cmp(&scores[x]));
    } else {
        sort_results(
            &mut res,
            a,
            p.sort.as_deref().unwrap_or("random"),
            p.seed.unwrap_or(1),
        );
    }
    if p.series.unwrap_or(1) == 1 {
        let mut seen = HashSet::new();
        res.retain(|&i| seen.insert(a[i as usize].series.as_str()));
    }
    let offset = p.offset.unwrap_or(0).min(res.len());
    let end = (offset + p.limit.unwrap_or(90).min(400)).min(res.len());
    let cards: Vec<Card> = res[offset..end].iter().map(|&i| lib.card(i)).collect();
    let images = if semantic { res.len() } else { images };
    Json(
        json!({"total": res.len(), "images": images, "offset": offset, "cards": cards, "facets": facets,
                "semantic": semantic, "semantic_requested": p.sem == Some(1)}),
    )
}

fn sort_results(res: &mut [u32], a: &[Asset], sort: &str, seed: u64) {
    match sort {
        "new" => res.sort_by(|x, y| a[*y as usize].created.cmp(&a[*x as usize].created)),
        "old" => res.sort_by(|x, y| a[*x as usize].created.cmp(&a[*y as usize].created)),
        "align" => res.sort_by(|x, y| a[*y as usize].align().total_cmp(&a[*x as usize].align())),
        _ => shuffle(res, seed),
    }
}

async fn asset(
    State(st): State<AppState>,
    Path(i): Path<usize>,
) -> Result<Json<Value>, StatusCode> {
    let lib = st.lib.read().expect("library lock");
    let x = lib.assets.get(i).ok_or(StatusCode::NOT_FOUND)?;
    let series: Vec<Card> = lib
        .series
        .get(&x.series)
        .map(|v| v.iter().map(|&k| lib.card(k)).collect())
        .unwrap_or_default();
    Ok(Json(json!({
        "i": i, "id": x.id, "path": format!("/{}", x.path),
        "sidecar": x.sidecar.as_ref().map(|s| format!("/{s}")),
        "type": x.kind, "salle": x.salle(), "subject": x.subject, "prompt": x.prompt,
        "anatomy": {"style": x.style, "theme": x.theme, "palette": x.palette, "lighting": x.lighting,
                    "framing": x.framing, "mood": x.mood, "detail": x.detail, "colour": x.colour_family},
        "colours": x.colours, "width": x.width, "height": x.height, "alignment": x.align(),
        "created": x.created, "series": series,
    })))
}

#[derive(Deserialize)]
struct SimParams {
    k: Option<usize>,
}

async fn similar(
    State(st): State<AppState>,
    Path(i): Path<usize>,
    Query(p): Query<SimParams>,
) -> Result<Json<Value>, StatusCode> {
    let lib = st.lib.read().expect("library lock");
    let x = lib.assets.get(i).ok_or(StatusCode::NOT_FOUND)?;
    let q = lib.vec(i);
    if q.iter().all(|v| *v == 0.0) {
        return Ok(Json(json!({"cards": []})));
    }
    let mut scored: Vec<(f32, u32)> = lib
        .assets
        .iter()
        .enumerate()
        .filter(|(j, y)| {
            *j != i
                && y.visible()
                && !y.near_duplicate
                && y.full_frame == x.full_frame
                && y.series != x.series
        })
        .map(|(j, _)| {
            (
                lib.vec(j).iter().zip(q).map(|(a, b)| a * b).sum::<f32>(),
                j as u32,
            )
        })
        .collect();
    scored.sort_unstable_by(|a, b| b.0.total_cmp(&a.0));
    let mut seen = HashSet::new();
    let cards: Vec<Value> = scored
        .into_iter()
        .filter(|(_, j)| seen.insert(lib.assets[*j as usize].series.clone()))
        .take(p.k.unwrap_or(24).min(100))
        .map(|(s, j)| json!({"score": s, "card": lib.card(j)}))
        .collect();
    Ok(Json(json!({"cards": cards})))
}

async fn salles(State(st): State<AppState>) -> Json<Value> {
    let lib = st.lib.read().expect("library lock");
    let mut by: HashMap<&str, Vec<u32>> = HashMap::new();
    for (i, a) in lib.assets.iter().enumerate() {
        if a.visible() && !a.near_duplicate {
            by.entry(a.salle()).or_default().push(i as u32);
        }
    }
    let out: Vec<Value> = SALLES
        .iter()
        .map(|(key, name, types)| {
            let mut ids = by.remove(key).unwrap_or_default();
            let n = ids.len();
            shuffle(&mut ids, 7);
            let mut seen = HashSet::new();
            let covers: Vec<Card> = ids
                .iter()
                .filter(|&&i| seen.insert(lib.assets[i as usize].kind.as_str()))
                .take(5)
                .map(|&i| lib.card(i))
                .collect();
            json!({"key": key, "name": name, "types": types, "count": n, "covers": covers})
        })
        .collect();
    Json(json!(out))
}

#[derive(Deserialize)]
struct AtlasParams {
    salle: Option<String>,
}

/// style x theme matrix for a room: count + one representative thumbnail per cell.
async fn atlas(State(st): State<AppState>, Query(p): Query<AtlasParams>) -> Json<Value> {
    let lib = st.lib.read().expect("library lock");
    let salle = p.salle.unwrap_or_else(|| "affiches".into());
    let mut cells: BTreeMap<(&str, &str), (usize, u32, f64)> = BTreeMap::new();
    for (i, a) in lib.assets.iter().enumerate() {
        if !a.visible() || a.near_duplicate || a.salle() != salle {
            continue;
        }
        let e = cells
            .entry((a.field("style"), a.field("theme")))
            .or_insert((0, i as u32, -1.0));
        e.0 += 1;
        if a.align() > e.2 {
            e.1 = i as u32;
            e.2 = a.align();
        }
    }
    let styles: Vec<&str> = cells
        .keys()
        .map(|k| k.0)
        .collect::<std::collections::BTreeSet<_>>()
        .into_iter()
        .collect();
    let themes: Vec<&str> = cells
        .keys()
        .map(|k| k.1)
        .collect::<std::collections::BTreeSet<_>>()
        .into_iter()
        .collect();
    let list: Vec<Value> = cells
        .iter()
        .map(|((s, t), (n, i, _))| json!({"style": s, "theme": t, "n": n, "thumb": lib.card(*i).thumb}))
        .collect();
    Json(json!({"styles": styles, "themes": themes, "cells": list}))
}

async fn reload(State(st): State<AppState>) -> Result<String, (StatusCode, String)> {
    let fresh = Library::load(&st.root).map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))?;
    let n = fresh.assets.len();
    *st.lib.write().expect("library lock") = fresh;
    Ok(format!("reloaded {n} assets"))
}

async fn info(State(st): State<AppState>) -> Json<Value> {
    let lib = st.lib.read().expect("library lock");
    let full = lib
        .assets
        .iter()
        .filter(|a| a.full_frame && a.visible())
        .count();
    let prompts = lib.series.len();
    Json(
        json!({"assets": lib.assets.len(), "full_frame": full, "series": prompts, "tokens": lib.index.len()}),
    )
}

fn app(state: AppState) -> Router {
    let lib_dir = state.root.join("library");
    Router::new()
        .route(
            "/",
            get(|| async {
                (
                    [(axum::http::header::CACHE_CONTROL, "no-store")],
                    Html(PAGE),
                )
            }),
        )
        .route("/api/search", get(search))
        .route("/api/asset/{i}", get(asset))
        .route("/api/similar/{i}", get(similar))
        .route("/api/salles", get(salles))
        .route("/api/atlas", get(atlas))
        .route("/api/info", get(info))
        .route("/api/reload", post(reload))
        .nest_service("/library", ServeDir::new(lib_dir))
        .with_state(state)
}

#[tokio::main]
async fn main() {
    let mut root = PathBuf::from(".");
    let mut port: u16 = 7878;
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--root" => root = PathBuf::from(args.next().expect("--root needs a path")),
            "--port" => {
                port = args
                    .next()
                    .and_then(|p| p.parse().ok())
                    .expect("--port needs a number")
            }
            "-h" | "--help" => {
                println!(
                    "alexandrie [--root DIR] [--port 7878]\nServes the image/prompt explorer on 127.0.0.1."
                );
                return;
            }
            other => {
                eprintln!("unknown argument: {other}");
                std::process::exit(2);
            }
        }
    }
    let lib = Library::load(&root).unwrap_or_else(|e| {
        eprintln!("cannot load library: {e}");
        std::process::exit(1)
    });
    println!(
        "loaded {} assets, {} series, {} index tokens",
        lib.assets.len(),
        lib.series.len(),
        lib.index.len()
    );
    let text_addr =
        std::env::var("ALEXANDRIE_TEXT_ADDR").unwrap_or_else(|_| "127.0.0.1:7879".into());
    let state = AppState {
        lib: Arc::new(RwLock::new(lib)),
        root,
        text_addr,
    };
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .unwrap_or_else(|e| {
            eprintln!("cannot bind {addr}: {e}");
            std::process::exit(1)
        });
    println!("Alexandrie explorer: http://{addr}");
    axum::serve(listener, app(state)).await.expect("server");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static N: AtomicUsize = AtomicUsize::new(0);

    fn root_with(json: &str, emb: Option<&[f32]>) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "alex-test-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::SeqCst)
        ));
        std::fs::create_dir_all(dir.join("library")).unwrap();
        std::fs::write(dir.join("library/index.json"), json).unwrap();
        if let Some(e) = emb {
            let bytes: Vec<u8> = e.iter().flat_map(|v| v.to_le_bytes()).collect();
            std::fs::write(dir.join("library/embeddings.f32"), bytes).unwrap();
        }
        dir
    }

    fn state(json: &str, emb: Option<&[f32]>) -> AppState {
        let root = root_with(json, emb);
        let lib = Library::load(&root).unwrap();
        // port 9 (discard) is never our encoder: semantic requests must fall back cleanly
        AppState {
            lib: Arc::new(RwLock::new(lib)),
            root,
            text_addr: "127.0.0.1:9".into(),
        }
    }

    fn asset(id: &str, series: &str, kind: &str, style: &str, extra: &str) -> String {
        let full = !matches!(kind, "icons" | "stickers");
        format!(
            r#"{{"id":"{id}","path":"p/{id}.webp","type":"{kind}","style":"{style}","theme":"space","status":"ok",
               "full_frame":{full},"series":"{series}","prompt":"A {kind} about a lighthouse in {style}",
               "created":"2026-11-2{}T00:00:00+00:00","width":832,"height":1280{extra}}}"#,
            id.len() % 9
        )
    }

    fn sample() -> String {
        let v = [
            asset(
                "a0",
                "a",
                "posters",
                "art_deco",
                r#","mood":"calm","scores":{"clip_alignment":0.30}"#,
            ),
            asset(
                "a1",
                "a",
                "posters",
                "art_deco",
                r#","mood":"calm","scores":{"clip_alignment":0.10}"#,
            ),
            asset("b0", "b", "landscapes", "watercolor", r#","mood":"epic""#),
            asset("c0", "c", "icons", "flat_vector", ""),
            asset(
                "d0",
                "d",
                "posters",
                "watercolor",
                r#","near_duplicate":true"#,
            ),
            asset(
                "e0",
                "e",
                "posters",
                "watercolor",
                r#","status":"rejected""#,
            )
            .replace(r#""status":"ok","#, ""),
        ];
        format!("[{}]", v.join(","))
    }

    async fn run(st: &AppState, q: &str) -> Value {
        let p: SearchParams = serde_urlencoded_from(q);
        search(State(st.clone()), Query(p)).await.0
    }

    fn serde_urlencoded_from(q: &str) -> SearchParams {
        let uri: axum::http::Uri = format!("/?{q}").parse().unwrap();
        Query::<SearchParams>::try_from_uri(&uri).unwrap().0
    }

    fn ids(v: &Value, st: &AppState) -> Vec<String> {
        let lib = st.lib.read().unwrap();
        v["cards"]
            .as_array()
            .unwrap()
            .iter()
            .map(|c| lib.assets[c["i"].as_u64().unwrap() as usize].id.clone())
            .collect()
    }

    #[test]
    fn index_series_and_salles() {
        let st = state(&sample(), None);
        let lib = st.lib.read().unwrap();
        assert_eq!(lib.docs_for_prefix("lighthouse").len(), 6);
        assert_eq!(lib.docs_for_prefix("deco"), vec![0, 1]);
        assert_eq!(lib.series["a"].len(), 2);
        assert!(!lib.series.contains_key("e")); // rejected assets are not part of a visible series
        assert_eq!(lib.assets[0].salle(), "affiches");
        assert_eq!(lib.assets[2].salle(), "mondes");
        assert_eq!(lib.assets[3].salle(), "elements");
        assert_eq!(lib.card(0).series_n, 2);
        assert!(lib.card(0).thumb.contains("/medium/")); // full-frame uses 640 px previews
        assert!(lib.card(3).thumb.contains("/thumbs/"));
    }

    #[tokio::test]
    async fn default_scope_is_full_frame_visible_one_per_series() {
        let st = state(&sample(), None);
        let r = run(&st, "sort=new").await;
        let mut got = ids(&r, &st);
        got.sort();
        // icons (element), near-duplicate and rejected are hidden; series "a" collapses to one image
        assert_eq!(r["total"], 2);
        assert_eq!(r["images"], 3);
        assert!(got == ["a0", "b0"] || got == ["a1", "b0"]);
        let r = run(&st, "series=0").await;
        assert_eq!(r["total"], 3);
        let r = run(&st, "salle=all&series=0").await;
        assert_eq!(r["total"], 4); // elements included
        let r = run(&st, "salle=elements").await;
        assert_eq!(ids(&r, &st), ["c0"]);
    }

    #[tokio::test]
    async fn words_facets_and_sorting() {
        let st = state(&sample(), None);
        let r = run(&st, "q=light%20deco&series=0").await;
        assert_eq!(r["total"], 2);
        let r = run(&st, "q=nothinglikethis").await;
        assert_eq!(r["total"], 0);
        // facet counts for "style" ignore the style filter itself but honour the others
        let r = run(&st, "style=art_deco&series=0").await;
        assert_eq!(r["total"], 2);
        let styles: Vec<(String, u64)> =
            serde_json::from_value(r["facets"]["style"].clone()).unwrap();
        assert!(
            styles.contains(&("watercolor".into(), 1)) && styles.contains(&("art_deco".into(), 2))
        );
        let types: Vec<(String, u64)> =
            serde_json::from_value(r["facets"]["type"].clone()).unwrap();
        assert_eq!(types, vec![("posters".to_string(), 2)]);
        let r = run(&st, "sort=align&series=0&type=posters").await;
        assert_eq!(ids(&r, &st), ["a0", "a1"]);
        let r = run(&st, "series=0&nofacets=1").await;
        assert!(r["facets"].as_object().unwrap().is_empty());
        let r = run(&st, "series=0&limit=1&offset=2").await;
        assert_eq!(r["cards"].as_array().unwrap().len(), 1);
    }

    #[tokio::test]
    async fn semantic_falls_back_to_words_without_encoder() {
        let st = state(&sample(), None);
        let r = run(&st, "sem=1&q=watercolor&series=0").await;
        assert_eq!(r["semantic"], false);
        assert_eq!(r["semantic_requested"], true);
        assert_eq!(r["total"], 1); // word search on "watercolor": only b0 is visible
    }

    #[tokio::test]
    async fn similar_ranks_by_cosine_excluding_own_series() {
        // 6 assets x 512 dims: a0 = e0 axis, a1 = same series, b0 close to a0, others orthogonal
        let mut emb = vec![0f32; 6 * DIM];
        emb[0] = 1.0; // a0
        emb[DIM] = 1.0; // a1 (same series as a0: must be excluded)
        emb[2 * DIM] = 0.9; // b0
        emb[2 * DIM + 1] = 0.1;
        emb[4 * DIM + 1] = 1.0; // d0 near-duplicate: excluded
        let st = state(&sample(), Some(&emb));
        let r = similar(State(st.clone()), Path(0), Query(SimParams { k: Some(5) }))
            .await
            .unwrap()
            .0;
        let got: Vec<u64> = r["cards"]
            .as_array()
            .unwrap()
            .iter()
            .map(|c| c["card"]["i"].as_u64().unwrap())
            .collect();
        assert_eq!(got.first(), Some(&2));
        assert!(!got.contains(&1) && !got.contains(&4) && !got.contains(&5));
    }

    #[tokio::test]
    async fn asset_returns_anatomy_and_series() {
        let st = state(&sample(), None);
        let r = asset_handler(&st, 0).await;
        assert_eq!(r["anatomy"]["mood"], "calm");
        assert_eq!(r["series"].as_array().unwrap().len(), 2);
        assert_eq!(r["salle"], "affiches");
    }

    async fn asset_handler(st: &AppState, i: usize) -> Value {
        super::asset(State(st.clone()), Path(i)).await.unwrap().0
    }

    #[test]
    fn shuffle_is_deterministic_permutation() {
        let mut a: Vec<u32> = (0..50).collect();
        let mut b = a.clone();
        shuffle(&mut a, 42);
        shuffle(&mut b, 42);
        assert_eq!(a, b);
        let mut s = a.clone();
        s.sort();
        assert_eq!(s, (0..50).collect::<Vec<_>>());
    }

    #[test]
    fn urlencode_is_safe() {
        assert_eq!(urlencode("a b&c=é"), "a%20b%26c%3D%C3%A9");
    }
}
