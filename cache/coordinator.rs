// The CLI owns the lifetime of one synchronous document. Keep all access to
// kakehashi's private loader and cache in the module that defines them.
pub(crate) use upstream::{DocumentLanguages as LanguageCoordinator, QueryMemo as CompiledQueries};

use super::{
    config_store, events, heuristic, loader, parser_pool, query_loader, query_store, registry,
};
mod upstream {
    use super::heuristic;
    use crate::preferences;

    include!("core/coordinator.rs");

    pub(crate) type QueryMemo = CompiledQueries;

    pub(crate) struct DocumentLanguages {
        core: LanguageCoordinator,
        configured: HashMap<String, LanguageSettings>,
        document_detection: std::sync::OnceLock<LanguageCoordinator>,
    }

    impl std::ops::Deref for DocumentLanguages {
        type Target = LanguageCoordinator;

        fn deref(&self) -> &Self::Target {
            &self.core
        }
    }

    impl DocumentLanguages {
        pub(crate) fn new() -> Self {
            Self {
                core: LanguageCoordinator::new(),
                configured: HashMap::new(),
                document_detection: Default::default(),
            }
        }

        pub(crate) fn configure_once(
            &mut self,
            mut settings: WorkspaceSettings,
            queries: Arc<Mutex<CompiledQueries>>,
        ) {
            // Raw captures need no lexical bindings. Keep Some(empty) so
            // a bindings-only override still disables implicit query lookup.
            for language in settings.languages.values_mut() {
                if let Some(items) = &mut language.queries {
                    items.retain(|item| {
                        item.kind.or_else(|| infer_query_kind(&item.path))
                            != Some(QueryKind::Bindings)
                    });
                }
            }
            self.core.compiled_queries = queries;
            self.config_store.update_from_settings(&settings);
            self.build_base_map(&settings.languages);
            self.configured = settings.languages;
        }

        pub(crate) fn candidate_language_for_document(
            &self,
            path: &str,
            text: &str,
        ) -> Option<String> {
            if self.configured.is_empty() {
                return self.core.candidate_language_for_document(path, text);
            }
            // Document detection normally collapses aliases. An explicit
            // parser or query must keep its own key, even for extensionless
            // paths. Never change the base map used by injection resolution.
            self.document_detection
                .get_or_init(|| {
                    let mut bases = self.base_map.read().unwrap().clone();
                    for (id, config) in &self.configured {
                        if config.queries.is_some() || config.parser.is_some() {
                            bases.insert(id.clone(), id.clone());
                        } else if self.grammar_base(id).is_none() {
                            bases.remove(id);
                        }
                    }
                    let mut detection = LanguageCoordinator::new();
                    detection.base_map = RwLock::new(bases);
                    detection
                })
                .candidate_language_for_document(path, text)
        }

        pub(crate) fn raw_extension(&self, path: &str, id: &str) -> bool {
            Path::new(path).extension().and_then(|e| e.to_str()) == Some(id)
                && !self.configured.contains_key(id)
                && heuristic::detect_from_token(id).is_none()
        }

        fn grammar_base(&self, id: &str) -> Option<String> {
            self.resolve_base(id).filter(|base| {
                self.configured
                    .get(base)
                    .is_none_or(|c| should_eager_load_language(base, c))
            })
        }

        pub(crate) fn derives_from_diff(&self, id: &str) -> bool {
            let mut base = self.grammar_base(id);
            for _ in 0..crate::MAX_LOADS {
                let Some(name) = base else { return false };
                if name == "diff" {
                    return true;
                }
                base = self.grammar_base(&name);
            }
            false
        }

        // Bound the exact recursive path through ensure_base_loaded before
        // entering it. Parser attempts are charged separately at lookup.
        fn charge_chain<'a>(&'a self, mut id: &'a str) -> bool {
            let mut seen = HashSet::new();
            while let Some(config) = self.configured.get(id)
                && let Some(base) = config.base.as_deref()
            {
                if !seen.insert(id) || !preferences::charge_load() {
                    preferences::fail();
                    return false;
                }
                if base == id
                    || self.has_current_parser_registration(base)
                    || self
                        .configured
                        .get(base)
                        .is_none_or(|c| !should_eager_load_language(base, c))
                {
                    break;
                }
                id = base;
            }
            true
        }

        pub(crate) fn ensure_language_loaded(&self, id: &str) -> LanguageLoadResult {
            if preferences::failed() {
                return LanguageLoadResult::default();
            }
            let Some(config) = self
                .configured
                .get(id)
                .filter(|c| should_eager_load_language(id, c))
            else {
                return self.core.ensure_language_loaded(id);
            };
            let generation = self
                .load_generation
                .load(std::sync::atomic::Ordering::Acquire);
            if let Some(result) = self.cached_load_verdict(id, generation) {
                return result;
            }
            let paths = self.config_store.search_paths();
            let result = if config.base.is_none() {
                self.load_single_language(id, config, &paths)
            } else if self.charge_chain(id) {
                self.load_derived_language(
                    id,
                    config,
                    &self.configured,
                    &paths,
                    &mut HashSet::new(),
                )
            } else {
                LanguageLoadResult::default()
            };
            if !result.success {
                self.configured_load_failures
                    .insert(id.to_owned(), generation);
            }
            result
        }

        fn prime(&self, id: &str) -> bool {
            if !self.ensure_language_loaded(id).success
                && let Some(base) = self.resolve_base(id)
            {
                self.ensure_language_loaded(&base);
            }
            preferences::failed() || self.try_load_with_base(id).is_some()
        }

        pub(crate) fn resolve_injection_language(
            &self,
            identifier: &str,
            content: &str,
        ) -> Option<(String, LanguageLoadResult)> {
            // Upstream expects configured parsers to be registered already.
            // Warm only candidates it will reach, then let it decide.
            if !self.configured.is_empty() {
                if identifier == "plaintext" {
                    self.prime(&self.resolve_base(identifier)?);
                } else if !self.prime(identifier)
                    && !heuristic::detect_from_token(identifier).is_some_and(|id| self.prime(&id))
                    && let Some(id) = heuristic::detect_from_first_line(content)
                {
                    self.prime(&id);
                }
            }
            if preferences::failed() {
                return None;
            }
            let resolved = self.core.resolve_injection_language(identifier, content);
            crate::lookahead::resolved(identifier, resolved.as_ref().map(|r| r.0.as_str()));
            resolved
        }
    }
}
