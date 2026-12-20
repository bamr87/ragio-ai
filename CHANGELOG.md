# Changelog

All notable changes to this project are documented in this file. It is written by [release-please](https://github.com/googleapis/release-please) from the Conventional Commit PR titles, and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Do not edit it by hand.

## [0.3.0](https://github.com/bamr87/ragio-ai/compare/v0.2.2...v0.3.0) (2026-12-20)


### Features

* ask about the sound of a selected passage (deep listen in the UI) ([eaa99cc](https://github.com/bamr87/ragio-ai/commit/eaa99cc719eda1866db7a17396c215220600bf69))
* read along word by word where Whisper timed the words ([a806d38](https://github.com/bamr87/ragio-ai/commit/a806d383083b15d3ae83e2454c439544689a004d))
* **ui:** a notebook of saved moments, with notes and exports ([3e9acd6](https://github.com/bamr87/ragio-ai/commit/3e9acd6dd7d54160613015276189080a32cb7a0f))


### Bug Fixes

* **rag:** keep the evidence a ranked prefix with contiguous labels ([d1b5cd4](https://github.com/bamr87/ragio-ai/commit/d1b5cd45d92a829f08c302c2fd83e0532a5a5f60))

## [0.2.2](https://github.com/bamr87/ragio-ai/compare/v0.2.1...v0.2.2) (2026-12-12)


### Bug Fixes

* transcribe under PyAV 19 and keep every cited clip playable ([040ef57](https://github.com/bamr87/ragio-ai/commit/040ef57d6c6696f00a521f4325941707cb3b86d6))
* transcribe under PyAV 19 and keep every cited clip playable ([db73f92](https://github.com/bamr87/ragio-ai/commit/db73f92820b481e7b3748186732e53dc83520f0c))

## [0.2.1](https://github.com/bamr87/ragio-ai/compare/v0.2.0...v0.2.1) (2026-12-08)


### Bug Fixes

* **api:** 503 and SSE error events when Qdrant or Ollama is down ([e17c6f1](https://github.com/bamr87/ragio-ai/commit/e17c6f17d0a89dda9eaba8c9a9c816c94781f165))
* **api:** a Qdrant 4xx is a 500, not an outage ([401ace2](https://github.com/bamr87/ragio-ai/commit/401ace2b62d4768e2d47084c0fdf51788be8155e))
* **api:** answer 503 and stream an error event when Qdrant or Ollama is down ([0aca56b](https://github.com/bamr87/ragio-ai/commit/0aca56b3791edc3b23181b36c0ebe67b10fc1cbc)), closes [#21](https://github.com/bamr87/ragio-ai/issues/21)
* **ui:** escape feed fields, label the question input, surface ask errors ([68e805a](https://github.com/bamr87/ragio-ai/commit/68e805ad56280f955b3eabe92f482d18e4d1c29a))
* **ui:** escape feed fields, label the question input, surface ask errors ([b978ff5](https://github.com/bamr87/ragio-ai/commit/b978ff5a05c355f3a17914f0e201fde379556c68))
* **ui:** no episode-page link when the episode has no page URL ([9591f23](https://github.com/bamr87/ragio-ai/commit/9591f23b198a8edbe3cd6cf5b2db9f7a31c3825a))

## [0.2.0](https://github.com/bamr87/ragio-ai/compare/v0.1.0...v0.2.0) (2026-11-18)


### Features

* **api:** add /healthz, /readyz and /version probes ([f667795](https://github.com/bamr87/ragio-ai/commit/f667795e36ac31932cea4ae9985ff1d588f0d601))
* **api:** add /healthz, /readyz and /version probes ([50fc007](https://github.com/bamr87/ragio-ai/commit/50fc0077544ffd332f76ef3aedfa5ff1ba4381f3)), closes [#6](https://github.com/bamr87/ragio-ai/issues/6)


### Bug Fixes

* **api:** clean errors for ffmpeg failures and non-finite clip times ([63fcdf7](https://github.com/bamr87/ragio-ai/commit/63fcdf78739328255a55a4d5782ad86ba0f80043))
* **api:** clean errors for ffmpeg failures and non-finite clip times ([7781f0e](https://github.com/bamr87/ragio-ai/commit/7781f0eb526665664110a65966e9211eec9b031b)), closes [#8](https://github.com/bamr87/ragio-ai/issues/8)
* **clips:** recreate a deleted clip cache before cutting ([877c681](https://github.com/bamr87/ragio-ai/commit/877c68173607cba81f9c05b475469e4098463d21))

## [0.1.0] - baseline

- Adopted release-please. Earlier history is in the git log.
