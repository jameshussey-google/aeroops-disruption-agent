"""Optional offline SDK shims activated ONLY when third-party wheels are unavailable.

In CI/CD and standard virtual environments where ``requirements.txt`` is installed,
``install_offline_stubs_if_needed()`` is a complete no-op and all tests exercise the
real ``pydantic``, ``google-adk``, ``google-genai``, and ``opentelemetry`` libraries.
"""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from contextlib import contextmanager
from enum import Enum
from typing import Any, Literal, get_args, get_origin, get_type_hints


def _is_available(name: str) -> bool:
    if name in sys.modules:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def _ensure_package(name: str) -> types.ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    mod = types.ModuleType(name)
    mod.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = mod
    if "." in name:
        parent_name, attr = name.rsplit(".", 1)
        parent = _ensure_package(parent_name)
        setattr(parent, attr, mod)
    return mod


def _install_pydantic_stub() -> None:
    if _is_available("pydantic"):
        return

    mod = types.ModuleType("pydantic")
    _UNSET = object()

    class ValidationError(ValueError):
        def __init__(self, errors: list[dict[str, Any]]) -> None:
            self._errors = errors
            super().__init__(errors[0]["msg"] if errors else "Validation failed")

        def errors(self) -> list[dict[str, Any]]:
            return list(self._errors)

    class _FieldInfo:
        def __init__(
            self,
            default: Any = _UNSET,
            *,
            default_factory: Any = None,
            min_length: int | None = None,
            max_length: int | None = None,
            pattern: str | None = None,
            ge: float | int | None = None,
            le: float | int | None = None,
            description: str = "",
        ) -> None:
            self.default = default
            self.default_factory = default_factory
            self.min_length = min_length
            self.max_length = max_length
            self.pattern = pattern
            self.ge = ge
            self.le = le
            self.description = description

    def Field(default: Any = ..., **kwargs: Any) -> Any:
        actual_default = _UNSET if default is ... else default
        return _FieldInfo(default=actual_default, **kwargs)

    def ConfigDict(**kwargs: Any) -> dict[str, Any]:
        return dict(kwargs)

    def field_validator(field_name: str) -> Any:
        def _decorator(fn: Any) -> Any:
            target = fn.__func__ if isinstance(fn, classmethod) else fn
            target._pydantic_validator_field = field_name
            return fn

        return _decorator

    class _ValidationInfo:
        def __init__(self, data: dict[str, Any]) -> None:
            self.data = data

    class BaseModel:
        model_config: dict[str, Any] = {}

        def __init__(self, **kwargs: Any) -> None:
            cls = self.__class__
            hints = get_type_hints(cls, include_extras=True)
            errors: list[dict[str, Any]] = []
            allowed = {k for k in hints if k != "model_config"}

            if cls.model_config.get("extra") == "forbid":
                for extra_key in kwargs:
                    if extra_key not in allowed:
                        errors.append(
                            {
                                "loc": (extra_key,),
                                "msg": f"Extra input '{extra_key}' not permitted",
                            }
                        )

            validators: dict[str, list[Any]] = {}
            for attr_name in dir(cls):
                raw_attr = getattr(cls, attr_name, None)
                func = getattr(raw_attr, "__func__", raw_attr)
                vfield = getattr(func, "_pydantic_validator_field", None)
                if vfield:
                    validators.setdefault(vfield, []).append(raw_attr)

            resolved: dict[str, Any] = {}
            for name, annotation in hints.items():
                if name == "model_config":
                    continue
                default_attr = getattr(cls, name, _UNSET)
                finfo = default_attr if isinstance(default_attr, _FieldInfo) else None

                if name in kwargs:
                    value = kwargs[name]
                elif finfo is not None:
                    if finfo.default_factory is not None:
                        value = finfo.default_factory()
                    elif finfo.default is not _UNSET:
                        value = finfo.default
                    else:
                        errors.append({"loc": (name,), "msg": f"Field '{name}' is required"})
                        continue
                elif default_attr is not _UNSET:
                    value = default_attr
                else:
                    errors.append({"loc": (name,), "msg": f"Field '{name}' is required"})
                    continue

                origin = get_origin(annotation)
                if origin is Literal:
                    if value not in get_args(annotation):
                        errors.append({"loc": (name,), "msg": f"Invalid literal value '{value}'"})
                        continue
                elif isinstance(annotation, type) and issubclass(annotation, Enum):
                    if not isinstance(value, annotation):
                        try:
                            value = annotation(value)
                        except ValueError:
                            errors.append({"loc": (name,), "msg": f"Invalid enum value '{value}'"})
                            continue
                elif annotation is float and isinstance(value, int) and not isinstance(value, bool):
                    value = float(value)

                if finfo is not None:
                    if finfo.min_length is not None and len(str(value)) < finfo.min_length:
                        msg = f"String should have at least {finfo.min_length} characters"
                        errors.append({"loc": (name,), "msg": msg})
                    if finfo.max_length is not None and len(str(value)) > finfo.max_length:
                        msg = f"String should have at most {finfo.max_length} characters"
                        errors.append({"loc": (name,), "msg": msg})
                    if finfo.pattern is not None and not re.match(finfo.pattern, str(value)):
                        msg = f"String should match pattern '{finfo.pattern}'"
                        errors.append({"loc": (name,), "msg": msg})
                    if finfo.ge is not None and value < finfo.ge:
                        msg = f"Input should be greater than or equal to {finfo.ge}"
                        errors.append({"loc": (name,), "msg": msg})
                    if finfo.le is not None and value > finfo.le:
                        msg = f"Input should be less than or equal to {finfo.le}"
                        errors.append({"loc": (name,), "msg": msg})

                for validator in validators.get(name, []):
                    try:
                        value = validator(value, _ValidationInfo(resolved))
                    except ValueError as exc:
                        errors.append({"loc": (name,), "msg": str(exc)})

                resolved[name] = value

            if errors:
                raise ValidationError(errors)

            for key, val in resolved.items():
                setattr(self, key, val)

        def _convert(self, value: Any, mode: str) -> Any:
            if isinstance(value, BaseModel):
                return value.model_dump(mode=mode)
            if isinstance(value, Enum):
                return value.value if mode == "json" else value
            if isinstance(value, list):
                return [self._convert(v, mode) for v in value]
            if isinstance(value, dict):
                return {k: self._convert(v, mode) for k, v in value.items()}
            return value

        def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
            return {k: self._convert(v, mode) for k, v in self.__dict__.items()}

    mod.BaseModel = BaseModel  # type: ignore[attr-defined]
    mod.ConfigDict = ConfigDict  # type: ignore[attr-defined]
    mod.Field = Field  # type: ignore[attr-defined]
    mod.ValidationError = ValidationError  # type: ignore[attr-defined]
    mod.field_validator = field_validator  # type: ignore[attr-defined]
    sys.modules["pydantic"] = mod


def _install_opentelemetry_stub() -> None:
    if _is_available("opentelemetry"):
        return

    otel = _ensure_package("opentelemetry")
    trace_mod = _ensure_package("opentelemetry.trace")
    sdk_mod = _ensure_package("opentelemetry.sdk")
    res_mod = _ensure_package("opentelemetry.sdk.resources")
    sdk_trace = _ensure_package("opentelemetry.sdk.trace")
    sdk_export = _ensure_package("opentelemetry.sdk.trace.export")

    class _Span:
        def __init__(self, name: str) -> None:
            self.name = name
            self.attributes: dict[str, Any] = {}

        def set_attribute(self, key: str, value: Any) -> None:
            self.attributes[key] = value

    class SpanExportResult(Enum):
        SUCCESS = 0
        FAILURE = 1

    class SpanExporter:
        def export(self, spans: list[Any]) -> SpanExportResult:
            return SpanExportResult.SUCCESS

    class ConsoleSpanExporter(SpanExporter):
        def export(self, spans: list[Any]) -> None:
            pass

    class SimpleSpanProcessor:
        def __init__(self, exporter: SpanExporter) -> None:
            self.exporter = exporter

        def on_end(self, span: _Span) -> None:
            self.exporter.export([span])

    class BatchSpanProcessor(SimpleSpanProcessor):
        pass

    class Resource:
        def __init__(self, attributes: dict[str, Any]) -> None:
            self.attributes = attributes

        @classmethod
        def create(cls, attributes: dict[str, Any]) -> Resource:
            return cls(dict(attributes))

    class _Tracer:
        def __init__(self, provider: TracerProvider) -> None:
            self._provider = provider

        @contextmanager
        def start_as_current_span(self, name: str) -> Any:
            span = _Span(name)
            yield span
            for proc in self._provider.processors:
                proc.on_end(span)

    class TracerProvider:
        def __init__(self, resource: Resource | None = None) -> None:
            self.resource = resource
            self.processors: list[SimpleSpanProcessor] = []

        def add_span_processor(self, processor: SimpleSpanProcessor) -> None:
            self.processors.append(processor)

        def get_tracer(self, name: str) -> _Tracer:
            return _Tracer(self)

    _state: dict[str, Any] = {"provider": TracerProvider()}

    def set_tracer_provider(provider: TracerProvider) -> None:
        _state["provider"] = provider

    def get_tracer(name: str) -> _Tracer:
        return _state["provider"].get_tracer(name)

    trace_mod.set_tracer_provider = set_tracer_provider  # type: ignore[attr-defined]
    trace_mod.get_tracer = get_tracer  # type: ignore[attr-defined]
    otel.trace = trace_mod  # type: ignore[attr-defined]
    res_mod.Resource = Resource  # type: ignore[attr-defined]
    sdk_trace.TracerProvider = TracerProvider  # type: ignore[attr-defined]
    sdk_export.BatchSpanProcessor = BatchSpanProcessor  # type: ignore[attr-defined]
    sdk_export.ConsoleSpanExporter = ConsoleSpanExporter  # type: ignore[attr-defined]
    sdk_export.SimpleSpanProcessor = SimpleSpanProcessor  # type: ignore[attr-defined]
    sdk_export.SpanExportResult = SpanExportResult  # type: ignore[attr-defined]
    sdk_export.SpanExporter = SpanExporter  # type: ignore[attr-defined]
    sdk_mod.resources = res_mod  # type: ignore[attr-defined]
    sdk_mod.trace = sdk_trace  # type: ignore[attr-defined]


def _install_google_adk_and_genai_stub() -> None:
    if _is_available("google.adk"):
        return

    _ensure_package("google")
    genai = _ensure_package("google.genai")
    genai_types = _ensure_package("google.genai.types")

    class Part:
        def __init__(self, text: str = "") -> None:
            self.text = text

        @classmethod
        def from_text(cls, *, text: str) -> Part:
            return cls(text=text)

    class Content:
        def __init__(self, *, role: str = "user", parts: list[Part] | None = None) -> None:
            self.role = role
            self.parts = parts or []

    genai_types.Part = Part  # type: ignore[attr-defined]
    genai_types.Content = Content  # type: ignore[attr-defined]
    genai.types = genai_types  # type: ignore[attr-defined]

    _ensure_package("google.adk")
    agents_mod = _ensure_package("google.adk.agents")
    cb_ctx_mod = _ensure_package("google.adk.agents.callback_context")
    cache_mod = _ensure_package("google.adk.agents.context_cache_config")
    apps_mod = _ensure_package("google.adk.apps")
    apps_app_mod = _ensure_package("google.adk.apps.app")
    tools_mod = _ensure_package("google.adk.tools")
    base_tool_mod = _ensure_package("google.adk.tools.base_tool")
    tool_ctx_mod = _ensure_package("google.adk.tools.tool_context")
    plugins_mod = _ensure_package("google.adk.plugins")
    base_plugin_mod = _ensure_package("google.adk.plugins.base_plugin")
    models_mod = _ensure_package("google.adk.models")
    llm_req_mod = _ensure_package("google.adk.models.llm_request")
    llm_resp_mod = _ensure_package("google.adk.models.llm_response")
    sessions_mod = _ensure_package("google.adk.sessions")
    memory_mod = _ensure_package("google.adk.memory")
    vmb_mod = _ensure_package("google.adk.memory.vertex_ai_memory_bank_service")
    runners_mod = _ensure_package("google.adk.runners")

    class _FlexibleObj:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

    class LlmAgent(_FlexibleObj):
        pass

    class SequentialAgent(_FlexibleObj):
        pass

    class App(_FlexibleObj):
        pass

    class EventsCompactionConfig(_FlexibleObj):
        pass

    class ContextCacheConfig(_FlexibleObj):
        pass

    class CallbackContext(_FlexibleObj):
        pass

    class BaseTool(_FlexibleObj):
        pass

    class ToolContext(_FlexibleObj):
        pass

    class BasePlugin:
        def __init__(self, *, name: str = "plugin") -> None:
            self.name = name

    class LlmRequest(_FlexibleObj):
        pass

    class LlmResponse(_FlexibleObj):
        pass

    class DatabaseSessionService(_FlexibleObj):
        pass

    class VertexAiSessionService(_FlexibleObj):
        pass

    class InMemoryMemoryService(_FlexibleObj):
        pass

    class VertexAiMemoryBankService(_FlexibleObj):
        pass

    class Runner(_FlexibleObj):
        pass

    agents_mod.LlmAgent = LlmAgent  # type: ignore[attr-defined]
    agents_mod.SequentialAgent = SequentialAgent  # type: ignore[attr-defined]
    cb_ctx_mod.CallbackContext = CallbackContext  # type: ignore[attr-defined]
    cache_mod.ContextCacheConfig = ContextCacheConfig  # type: ignore[attr-defined]
    apps_mod.App = App  # type: ignore[attr-defined]
    apps_mod.EventsCompactionConfig = EventsCompactionConfig  # type: ignore[attr-defined]
    apps_app_mod.App = App  # type: ignore[attr-defined]
    apps_app_mod.EventsCompactionConfig = EventsCompactionConfig  # type: ignore[attr-defined]
    base_tool_mod.BaseTool = BaseTool  # type: ignore[attr-defined]
    tool_ctx_mod.ToolContext = ToolContext  # type: ignore[attr-defined]
    tools_mod.base_tool = base_tool_mod  # type: ignore[attr-defined]
    tools_mod.tool_context = tool_ctx_mod  # type: ignore[attr-defined]
    base_plugin_mod.BasePlugin = BasePlugin  # type: ignore[attr-defined]
    plugins_mod.base_plugin = base_plugin_mod  # type: ignore[attr-defined]
    llm_req_mod.LlmRequest = LlmRequest  # type: ignore[attr-defined]
    llm_resp_mod.LlmResponse = LlmResponse  # type: ignore[attr-defined]
    models_mod.llm_request = llm_req_mod  # type: ignore[attr-defined]
    models_mod.llm_response = llm_resp_mod  # type: ignore[attr-defined]
    sessions_mod.DatabaseSessionService = DatabaseSessionService  # type: ignore[attr-defined]
    sessions_mod.VertexAiSessionService = VertexAiSessionService  # type: ignore[attr-defined]
    memory_mod.InMemoryMemoryService = InMemoryMemoryService  # type: ignore[attr-defined]
    vmb_mod.VertexAiMemoryBankService = VertexAiMemoryBankService  # type: ignore[attr-defined]
    runners_mod.Runner = Runner  # type: ignore[attr-defined]


def install_offline_stubs_if_needed() -> None:
    """Install lightweight shims only when third-party wheels are absent."""
    _install_pydantic_stub()
    _install_opentelemetry_stub()
    _install_google_adk_and_genai_stub()
