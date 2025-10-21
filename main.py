from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from typing import List, Dict, Any
import uvicorn, json, os, math
from datetime import datetime, timezone
from fastapi.responses import HTMLResponse, FileResponse

app = FastAPI(title="Glebany Reno Pricing Sandbox")

DATA_DIR = os.environ.get("DATA_DIR", "data")
PRICES_PATH = os.path.join(DATA_DIR, "prices.json")
REAL_JOBS_PATH = os.path.join(DATA_DIR, "real-jobs.json")

def load_json(path, default=None):
    try:
        with open(path, "r") as fh:
            return json.load(fh)
    except Exception:
        return default if default is not None else {}

prices = load_json(PRICES_PATH, {})
real_jobs = load_json(REAL_JOBS_PATH, [])

class Item(BaseModel):
    job_type: str
    inputs: Dict[str, Any]
    region: str
    include_tax: bool = False
    complexity: float = 1.0

class EstimateRequest(BaseModel):
    items: List[Item]

@app.get("/healthz")
def healthz():
    return {"status":"ok"}

@app.get("/readyz")
def readyz():
    return {"status":"ready"}

@app.get("/version")
def version():
    updated_at = datetime.now(timezone.utc).isoformat()
    return {"version":"sandbox-0.2.0","updated_at": updated_at, "schema_version":"v1"}

@app.get("/refresh")
def refresh():
    # Reload data files
    global prices, real_jobs
    prices = load_json(PRICES_PATH, {})
    real_jobs = load_json(REAL_JOBS_PATH, [])
    return {"status":"refreshed","updated_at": datetime.now(timezone.utc).isoformat()}

@app.post("/estimate")
def estimate(req: EstimateRequest):
    global prices
    lines = []
    batch_total = 0.0
    total_days_low = 0.0
    total_days_high = 0.0
    for i, it in enumerate(req.items):
        jt = it.job_type.lower()
        region = it.region if it.region in prices.get("region_multipliers", {}) else "Durham"
        # Determine unit and quantity (pick first numeric input)
        quantity = 1.0
        input_key = None
        for k, v in it.inputs.items():
            if isinstance(v, (int, float)):
                quantity = float(v)
                input_key = k
                break
        # Base rate lookup
        base_rates = prices.get("base_rates", {})
        base_rate = base_rates.get(jt, base_rates.get("default", 25.0))
        # Region multiplier
        region_mul = prices.get("region_multipliers", {}).get(region, 1.0)
        # Productivity / crew adjustments
        productivity = prices.get("productivity", {}).get("default_sqft_per_day", 200)
        crew_size = prices.get("crew_size", {}).get("default", 2)
        complexity = float(it.complexity) if it.complexity else 1.0
        # Compute subtotal: base_rate * quantity * region_mul * complexity
        subtotal = base_rate * quantity * region_mul * complexity
        # Estimate days (heuristic): for sqft-based: quantity / productivity; for points/fixtures: quantity * fixed
        if input_key and "sq" in input_key:
            est_low = max(0.1, (quantity / productivity) / crew_size)
            est_high = max(0.1, (quantity / (productivity*0.6)) / crew_size)
        else:
            # per point/fixture jobs - assume 0.1 to 0.5 days per unit scaled
            est_low = max(0.05, 0.05 * quantity * complexity)
            est_high = max(0.1, 0.2 * quantity * complexity)
        # Tax handling
        include_tax = bool(it.include_tax)
        hst = prices.get("HST", 0.13) if include_tax else 0.0
        # Compose line
        line = {
            "line_id": i+1,
            "job_type": jt,
            "region": region,
            "input_key": input_key or "qty",
            "quantity": quantity,
            "unit_rate": round(base_rate * region_mul * complexity, 4),
            "subtotal": round(subtotal,2),
            "include_tax": include_tax,
            "hst": round(subtotal * hst,2) if include_tax else 0.0,
            "est_days_low": round(est_low,3),
            "est_days_high": round(est_high,3)
        }
        lines.append(line)
        batch_total += subtotal + (line['hst'] if include_tax else 0.0)
        total_days_low += est_low
        total_days_high += est_high
    response = {
        "lines": lines,
        "batch_total": round(batch_total,2),
        "total_days_low": round(total_days_low,3),
        "total_days_high": round(total_days_high,3)
    }
    # Append to real-jobs log
    try:
        if isinstance(real_jobs, list):
            real_jobs.append(response)
            with open(REAL_JOBS_PATH, "w") as fh:
                json.dump(real_jobs, fh, indent=2)
    except Exception:
        pass
    return response

@app.get("/workorder/html", response_class=HTMLResponse)
def workorder_html():
    html = "<html><body><h1>Work Orders (Sandbox)</h1><p>Use /export_csv to download CSV.</p></body></html>"
    return HTMLResponse(content=html, status_code=200)

@app.get("/export_csv")
def export_csv():
    import csv, io, tempfile
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["batch_total","total_days_low","total_days_high","lines_count"])
    for batch in real_jobs:
        writer.writerow([batch.get("batch_total"), batch.get("total_days_low"), batch.get("total_days_high"), len(batch.get("lines",[]))])
    buf.seek(0)
    return FileResponse(path_or_fileobj=buf, media_type="text/csv", filename="real_jobs_summary.csv")

if __name__ == '__main__':
    uvicorn.run(app, host='0.0.0.0', port=int(os.environ.get('PORT', 10000)))
