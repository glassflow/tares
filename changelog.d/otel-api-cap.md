Fixed
A fresh install answered 500 on every request, `/health` and the console included, because it picked up opentelemetry-api 1.46.0, released on 2026-12-04, which FastAPI 0.165 calls in a way it no longer accepts. Tares now holds opentelemetry-api and opentelemetry-sdk below 1.46 until that is fixed upstream.
