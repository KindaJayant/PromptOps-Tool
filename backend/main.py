import asyncio
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from typing import List, Optional
import difflib
from datetime import datetime
import json

import models, schemas, database, llm
from database import engine, get_db

PRODUCTION_PASS_RATE_DROP_THRESHOLD = 0.10

# Create DB tables
models.Base.metadata.create_all(bind=engine)

app = FastAPI(title="PromptOps API")

# Enable CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Prompts
@app.post("/prompts", response_model=schemas.PromptSchema)
def create_prompt(prompt: schemas.PromptCreate, db: Session = Depends(get_db)):
    db_prompt = models.Prompt(name=prompt.name, description=prompt.description)
    db.add(db_prompt)
    db.commit()
    db.refresh(db_prompt)
    return db_prompt

@app.get("/prompts", response_model=List[schemas.PromptListItemSchema])
def list_prompts(db: Session = Depends(get_db)):
    return db.query(models.Prompt).all()

@app.get("/prompts/{prompt_id}", response_model=schemas.PromptListItemSchema)
def get_prompt(prompt_id: int, db: Session = Depends(get_db)):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")
    return db_prompt

@app.put("/prompts/{prompt_id}", response_model=schemas.PromptListItemSchema)
def update_prompt(prompt_id: int, prompt_update: schemas.PromptCreate, db: Session = Depends(get_db)):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")
    db_prompt.name = prompt_update.name
    db_prompt.description = prompt_update.description
    db.commit()
    db.refresh(db_prompt)
    return db_prompt

@app.delete("/prompts/{prompt_id}")
def delete_prompt(prompt_id: int, db: Session = Depends(get_db)):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")
    db.delete(db_prompt)
    db.commit()
    return {"status": "deleted"}

# Versions
@app.post("/prompts/{prompt_id}/versions", response_model=schemas.PromptVersionSchema)
def create_version(prompt_id: int, version: schemas.VersionCreate, db: Session = Depends(get_db)):
    # Get the highest version number
    last_version = db.query(models.PromptVersion).filter(models.PromptVersion.prompt_id == prompt_id).order_by(models.PromptVersion.version_number.desc()).first()
    next_num = 1 if not last_version else last_version.version_number + 1
    
    db_version = models.PromptVersion(
        prompt_id=prompt_id,
        version_number=next_num,
        content=version.content,
        commit_message=version.commit_message
    )
    db.add(db_version)
    db.commit()
    db.refresh(db_version)
    return db_version

@app.get("/prompts/{prompt_id}/versions", response_model=List[schemas.PromptVersionSchema])
def list_versions(prompt_id: int, db: Session = Depends(get_db)):
    return db.query(models.PromptVersion).filter(models.PromptVersion.prompt_id == prompt_id).all()

@app.get("/versions/{version_id}", response_model=schemas.PromptVersionSchema)
def get_version(version_id: int, db: Session = Depends(get_db)):
    db_version = db.query(models.PromptVersion).filter(models.PromptVersion.id == version_id).first()
    if not db_version:
        raise HTTPException(status_code=404, detail="Version not found")
    return db_version


def latest_suite(version):
    """Only a full batch against today's immutable test case IDs is comparable."""
    history = version.test_runs
    if not history:
        return []
    timestamp = max(row.ran_at for row in history)
    batch = [row for row in history if row.ran_at == timestamp]
    expected = sorted(case.id for case in version.prompt.test_cases)
    if sorted(row.test_case_id for row in batch) != expected:
        return []
    if any(row.reasoning == "Test run failed due to LLM error." for row in batch):
        return []
    return batch


def get_version_pass_rate(version: models.PromptVersion) -> Optional[float]:
    runs = latest_suite(version)
    if not runs:
        return None
    passed_count = sum(1 for run in runs if run.passed)
    return passed_count / len(runs)

@app.post("/versions/{version_id}/tag", response_model=schemas.PromptVersionSchema)
def update_tag(version_id: int, tag_data: schemas.TagUpdate, db: Session = Depends(get_db)):
    db_version = db.query(models.PromptVersion).filter(models.PromptVersion.id == version_id).first()
    if not db_version:
        raise HTTPException(status_code=404, detail="Version not found")

    if tag_data.tag == "production":
        candidate_pass_rate = get_version_pass_rate(db_version)
        if candidate_pass_rate is None:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "production_eval_required",
                    "message": "Run evals on this version before promoting it to production.",
                },
            )

        baseline_version = (
            db.query(models.PromptVersion)
            .filter(
                models.PromptVersion.prompt_id == db_version.prompt_id,
                models.PromptVersion.tag == "production",
                models.PromptVersion.id != db_version.id,
            )
            .order_by(models.PromptVersion.created_at.desc())
            .first()
        )

        if baseline_version:
            baseline_pass_rate = get_version_pass_rate(baseline_version)
            if baseline_pass_rate is None:
                raise HTTPException(status_code=409, detail={
                    "code": "production_eval_required",
                    "message": "Re-run the current production version on the same suite first.",
                })
            else:
                pass_rate_drop = round(baseline_pass_rate - candidate_pass_rate, 12)
                if pass_rate_drop > PRODUCTION_PASS_RATE_DROP_THRESHOLD and not tag_data.force:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "promotion_guardrail_failed",
                            "message": "This version is testing worse than the current production tag.",
                            "candidate_pass_rate": candidate_pass_rate,
                            "baseline_pass_rate": baseline_pass_rate,
                            "drop": pass_rate_drop,
                            "threshold": PRODUCTION_PASS_RATE_DROP_THRESHOLD,
                        },
                    )

        (
            db.query(models.PromptVersion)
            .filter(
                models.PromptVersion.prompt_id == db_version.prompt_id,
                models.PromptVersion.tag == "production",
                models.PromptVersion.id != db_version.id,
            )
            .update({models.PromptVersion.tag: None}, synchronize_session=False)
        )

    db_version.tag = tag_data.tag
    db.commit()
    db.refresh(db_version)
    return db_version


@app.post("/prompts/{prompt_id}/playground-run", response_model=schemas.PlaygroundRunResponse)
async def playground_run(
    prompt_id: int,
    payload: schemas.PlaygroundRunRequest,
    db: Session = Depends(get_db),
):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")

    rendered_prompt = llm.render_template(payload.content, payload.input_data or "")
    actual_output = await llm.call_llm(payload.content, payload.input_data or "")
    return {
        "rendered_prompt": rendered_prompt,
        "actual_output": actual_output,
    }

@app.post("/versions/{version_id}/rollback", response_model=schemas.PromptVersionSchema)
def rollback_version(version_id: int, db: Session = Depends(get_db)):
    target_version = db.query(models.PromptVersion).filter(models.PromptVersion.id == version_id).first()
    if not target_version:
        raise HTTPException(status_code=404, detail="Version not found")
    
    # Get highest version number for this prompt
    last_version = db.query(models.PromptVersion).filter(models.PromptVersion.prompt_id == target_version.prompt_id).order_by(models.PromptVersion.version_number.desc()).first()
    next_num = last_version.version_number + 1
    
    new_version = models.PromptVersion(
        prompt_id=target_version.prompt_id,
        version_number=next_num,
        content=target_version.content,
        commit_message=f"Rollback to v{target_version.version_number}",
        tag=None
    )
    db.add(new_version)
    db.commit()
    db.refresh(new_version)
    return new_version

# Diff
@app.get("/diff", response_model=List[schemas.DiffLine])
def get_diff(v1: int, v2: int, db: Session = Depends(get_db)):
    ver1 = db.query(models.PromptVersion).filter(models.PromptVersion.id == v1).first()
    ver2 = db.query(models.PromptVersion).filter(models.PromptVersion.id == v2).first()
    
    if not ver1 or not ver2:
        raise HTTPException(status_code=404, detail="One or both versions not found")
    
    diff = difflib.unified_diff(
        ver1.content.splitlines(),
        ver2.content.splitlines(),
        fromfile=f"v{ver1.version_number}",
        tofile=f"v{ver2.version_number}",
        lineterm=""
    )
    
    result = []
    # Skip the first 3 lines of unified_diff (header)
    lines = list(diff)
    for line in lines[3:] if len(lines) > 3 else lines:
        if line.startswith('+'):
            result.append({"type": "added", "content": line[1:]})
        elif line.startswith('-'):
            result.append({"type": "removed", "content": line[1:]})
        else:
            result.append({"type": "unchanged", "content": line})
            
    return result

# Test Cases
@app.post("/prompts/{prompt_id}/test-cases", response_model=schemas.TestCaseSchema)
def create_test_case(prompt_id: int, test_case: schemas.TestCaseCreate, db: Session = Depends(get_db)):
    db_test_case = models.TestCase(
        prompt_id=prompt_id,
        input=test_case.input,
        expected_output=test_case.expected_output
    )
    db.add(db_test_case)
    db.commit()
    db.refresh(db_test_case)
    return db_test_case

@app.post("/prompts/{prompt_id}/test-cases/import", response_model=schemas.TestCaseImportResponse)
def import_test_cases(
    prompt_id: int,
    payload: schemas.TestCaseImportRequest,
    db: Session = Depends(get_db),
):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")

    if not payload.test_cases:
        raise HTTPException(status_code=400, detail="No test cases provided")

    imported_cases = []
    for test_case in payload.test_cases:
        db_test_case = models.TestCase(
            prompt_id=prompt_id,
            input=test_case.input,
            expected_output=test_case.expected_output,
        )
        db.add(db_test_case)
        imported_cases.append(db_test_case)

    db.commit()
    for test_case in imported_cases:
        db.refresh(test_case)

    return {
        "imported_count": len(imported_cases),
        "test_cases": imported_cases,
    }

@app.get("/prompts/{prompt_id}/test-cases", response_model=List[schemas.TestCaseSchema])
def list_test_cases(prompt_id: int, db: Session = Depends(get_db)):
    return db.query(models.TestCase).filter(models.TestCase.prompt_id == prompt_id).all()

# Test Runs
async def run_single_test(tc: models.TestCase, version_content: str, version_id: int, db: Session):
    try:
        actual_output = await llm.call_llm(version_content, tc.input)
        judge_result = await llm.run_judge(tc.expected_output, actual_output)
        
        score = judge_result.get("score", 0.0)
        reasoning = judge_result.get("reasoning", "No reasoning provided")
        passed = score >= 0.7
        
        db_run = models.TestRun(
            prompt_version_id=version_id,
            test_case_id=tc.id,
            actual_output=actual_output,
            score=score,
            reasoning=reasoning,
            passed=passed
        )
        return db_run, passed
    except Exception as e:
        db_run = models.TestRun(
            prompt_version_id=version_id,
            test_case_id=tc.id,
            actual_output="Provider unavailable",
            score=0.0,
            reasoning="Test run failed due to LLM error.",
            passed=False
        )
        return db_run, False

@app.post("/versions/{version_id}/run-tests", response_model=schemas.TestRunResults)
async def run_tests(version_id: int, db: Session = Depends(get_db)):
    db_version = db.query(models.PromptVersion).filter(models.PromptVersion.id == version_id).first()
    if not db_version:
        raise HTTPException(status_code=404, detail="Version not found")
    
    test_cases = db.query(models.TestCase).filter(models.TestCase.prompt_id == db_version.prompt_id).all()
    if not test_cases:
        return {"results": [], "pass_rate": 0.0}
    
    # Run tests in parallel
    tasks = [run_single_test(tc, db_version.content, version_id, db) for tc in test_cases]
    run_output = await asyncio.gather(*tasks)
    
    results = []
    passed_count = 0
    batch_time = datetime.utcnow()
    for db_run, passed in run_output:
        db_run.ran_at = batch_time
        db.add(db_run)
        results.append(db_run)
        if passed:
            passed_count += 1
            
    db.commit()
    for r in results:
        db.refresh(r)
        
    pass_rate = (passed_count / len(test_cases)) if test_cases else 1.0
    return {"results": results, "pass_rate": pass_rate}

@app.get("/versions/{version_id}/test-runs", response_model=List[schemas.TestRunSchema])
def list_test_runs(version_id: int, db: Session = Depends(get_db)):
    return db.query(models.TestRun).filter(models.TestRun.prompt_version_id == version_id).all()


@app.get("/prompts/{prompt_id}/test-case-matrix", response_model=schemas.TestCaseMatrixResponse)
def get_test_case_matrix(prompt_id: int, db: Session = Depends(get_db)):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")

    versions = sorted(db_prompt.versions, key=lambda version: version.version_number)
    test_cases = sorted(db_prompt.test_cases, key=lambda test_case: test_case.id)

    rows = []
    for test_case in test_cases:
        version_results = []
        for version in versions:
            matching_runs = [
                run for run in latest_suite(version)
                if run.test_case_id == test_case.id
            ]
            if not matching_runs:
                continue

            latest_run = max(matching_runs, key=lambda run: run.ran_at)
            version_results.append({
                "version_id": version.id,
                "version_number": version.version_number,
                "score": latest_run.score,
                "passed": latest_run.passed,
                "ran_at": latest_run.ran_at,
            })

        rows.append({
            "test_case_id": test_case.id,
            "input": test_case.input,
            "expected_output": test_case.expected_output,
            "versions": version_results,
        })

    return {
        "prompt_id": db_prompt.id,
        "rows": rows,
    }

# Analytics & Export
@app.get("/prompts/{prompt_id}/analytics", response_model=schemas.PromptAnalytics)
def get_analytics(prompt_id: int, db: Session = Depends(get_db)):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")
    
    version_stats = []
    for version in db_prompt.versions:
        runs = latest_suite(version)
        if not runs:
            version_stats.append({
                "version_id": version.id,
                "version_number": version.version_number,
                "pass_rate": 0.0,
                "avg_score": 0.0,
                "total_runs": 0
            })
            continue
        
        passed = sum(1 for r in runs if r.passed)
        total_score = sum(r.score for r in runs if r.score is not None)
        
        version_stats.append({
            "version_id": version.id,
            "version_number": version.version_number,
            "pass_rate": passed / len(runs),
            "avg_score": total_score / len(runs),
            "total_runs": len(runs)
        })
        
    return {
        "prompt_id": db_prompt.id,
        "name": db_prompt.name,
        "version_stats": version_stats
    }

@app.get("/prompts/{prompt_id}/export", response_model=schemas.ExportSchema)
def export_prompt(prompt_id: int, db: Session = Depends(get_db)):
    db_prompt = db.query(models.Prompt).filter(models.Prompt.id == prompt_id).first()
    if not db_prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")
    
    test_cases = db.query(models.TestCase).filter(models.TestCase.prompt_id == prompt_id).all()
    
    return {
        "prompt": db_prompt,
        "test_cases": test_cases
    }
