"""默认 OpenAI 模型回归守卫（Issue #171）。

gpt-3.5-turbo 已于 2026-10-23 停用，OpenAI 推荐的替代模型是
gpt-5.6-terra。默认配置、各 AI 路径的兜底默认值、README 示例与设置页
提示必须保持一致，避免只改一处后其它路径继续引用已停用的模型。
"""
import json
import pathlib
import re
from unittest.mock import patch

from modules import ai_fallback_client as afc
from modules.config_manager import DEFAULT_CONFIG
from modules.subtitle_translator import TranslationConfig

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_MODEL = "gpt-5.6-terra"
RETIRED_MODEL = "gpt-3.5-turbo"


def test_default_config_uses_replacement_model():
    assert DEFAULT_CONFIG["OPENAI_MODEL_NAME"] == DEFAULT_MODEL


def test_translation_config_default_uses_replacement_model():
    assert TranslationConfig().model_name == DEFAULT_MODEL


def test_ai_client_endpoint_default_uses_replacement_model():
    with patch.object(afc, "_load_global_config", return_value={}):
        endpoint = afc._build_endpoint("OPENAI_", {"OPENAI_API_KEY": "k"})
    assert endpoint["model"] == DEFAULT_MODEL


def test_fallback_only_endpoint_uses_replacement_model():
    # 仅配置兜底端点时，主端点模型不存在，兜底模型应回退到新的默认模型
    cfg = {"FALLBACK_OPENAI_API_KEY": "k2"}
    with patch.object(afc, "_load_global_config", return_value={}), \
         patch.object(afc, "_make_raw_client", side_effect=lambda ep, **kw: dict(ep)):
        client = afc.get_ai_client(cfg)
    assert client["model"] == DEFAULT_MODEL


def test_readme_sample_uses_replacement_model():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    samples = [
        json.loads(block)
        for block in re.findall(r"```json\s*(\{.*?\})\s*```", readme, re.S)
        if '"OPENAI_MODEL_NAME"' in block
    ]
    assert samples, "README 中未找到包含 OPENAI_MODEL_NAME 的配置示例"
    assert all(sample["OPENAI_MODEL_NAME"] == DEFAULT_MODEL for sample in samples)


def test_settings_placeholder_suggests_replacement_model():
    template = (REPO_ROOT / "templates" / "settings.html").read_text(encoding="utf-8")
    line = next(line for line in template.splitlines() if 'id="openai-model"' in line)
    assert f'placeholder="如 {DEFAULT_MODEL}"' in line


def test_retired_model_is_not_hardcoded_in_runtime_sources():
    offenders = []
    for pattern in ("modules/*.py", "templates/*.html"):
        for path in sorted(REPO_ROOT.glob(pattern)):
            if RETIRED_MODEL in path.read_text(encoding="utf-8"):
                offenders.append(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == [], f"运行时源码仍引用已停用模型 {RETIRED_MODEL}: {offenders}"
