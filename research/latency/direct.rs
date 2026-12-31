// Test driver for kakehashi v1.1.0. The fixture is loaded once outside
// the measurement. All requests below are typed calls in the same process.
use std::time::Instant;
use futures::StreamExt;
use kakehashi::lsp::Kakehashi;
use tower_lsp_server::{LanguageServer, LspService, ls_types::*};
use serde_json::json;

unsafe extern "C" {
    fn mark_phase(n: i32);
}

fn main() {
    let (init, documents): (InitializeParams, Vec<TextDocumentItem>) =
        serde_json::from_reader(std::io::stdin()).unwrap();
    kakehashi::config::set_config_file_override(vec![std::env::args().nth(1).unwrap().into()]);
    let epoch = Instant::now();
    let runtime = tokio::runtime::Runtime::new().unwrap();
    let (setup, rows, stop, legend) = runtime.block_on(async {
        let (service, mut events) = LspService::new(Kakehashi::new);
        let drain = tokio::spawn(async move {
            while let Some(event) = events.next().await {
                if event.method() == "window/showMessage"
                    && event.params().is_some_and(|p| p["type"] == 1) {
                    eprintln!("configuration error");
                    std::process::exit(2);
                }
            }
        });
        let engine = service.inner();
        let info = engine.initialize(init).await.unwrap();
        engine.initialized(InitializedParams {}).await;
        let setup = epoch.elapsed().as_nanos();
        let mut rows = vec![];
        for (i, doc) in documents.into_iter().enumerate() {
            unsafe { mark_phase(i as i32) };
            let id = TextDocumentIdentifier { uri: doc.uri.clone() };
            let start = Instant::now();
            engine.did_open(DidOpenTextDocumentParams { text_document: doc }).await;
            let opened = start.elapsed().as_nanos();
            let tokens = engine.semantic_tokens_full(SemanticTokensParams {
                text_document: id.clone(),
                work_done_progress_params: Default::default(),
                partial_result_params: Default::default(),
            }).await.unwrap();
            let full = start.elapsed().as_nanos();
            unsafe { mark_phase(-1) };
            engine.did_close(DidCloseTextDocumentParams { text_document: id }).await;
            let closed = start.elapsed().as_nanos();
            rows.push((opened, full, closed, tokens));
        }
        let stop = Instant::now();
        engine.shutdown().await.unwrap();
        drop(service);
        tokio::time::timeout(std::time::Duration::from_secs(2), drain).await.unwrap().unwrap();
        (setup, rows, stop, info.capabilities.semantic_tokens_provider)
    });
    drop(runtime);
    let shutdown = stop.elapsed().as_nanos();
    println!("{}", json!([setup, rows, shutdown, legend]));
}
