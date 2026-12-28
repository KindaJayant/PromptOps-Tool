import os
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
import asyncio
from unittest.mock import AsyncMock, patch
import pytest
import main as api
from database import SessionLocal
from models import Prompt, PromptVersion, TestCase
from schemas import TagUpdate


def test_promotion():
    db = SessionLocal()
    prompt = Prompt(name="fixture")
    old, new = [PromptVersion(prompt=prompt, content="route", version_number=i) for i in [1,2]]
    prompt.test_cases = [TestCase(input=str(i),expected_output="A") for i in range(10)]
    db.add(prompt)
    db.commit()

    def run(v,n):
        scores = [{"score":int(i<n)} for i in range(len(prompt.test_cases))]
        with patch.object(api.llm,"call_llm",AsyncMock(return_value="A")), patch.object(api.llm,"run_judge",AsyncMock(side_effect=scores)):
            asyncio.run(api.run_tests(v.id,db))

    def promote(v):
        api.update_tag(v.id,TagUpdate(tag="production"),db)

    run(old,10)
    promote(old)
    run(new,10)
    run(new,8)
    assert api.get_version_pass_rate(new)==.8
    with pytest.raises(api.HTTPException) as error:
        promote(new)
    assert error.value.status_code==409
    prompt.test_cases.append(TestCase(input="extra",expected_output="A"))
    db.commit()
    assert api.get_version_pass_rate(old) is None
    run(new,11)
    with pytest.raises(api.HTTPException):
        promote(new)
    run(old,11)
    run(new,10)
    promote(new)
    assert new.tag=="production"
    assert api.rollback_version(new.id,db).tag is None
