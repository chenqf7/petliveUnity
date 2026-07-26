from fastapi import FastAPI

app = FastAPI(title="Pet Companion Risk Slice")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
