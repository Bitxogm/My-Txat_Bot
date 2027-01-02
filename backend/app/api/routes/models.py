"""Models of every provider for the selector."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.api.dependencies import get_app_settings, get_llm_provider
from app.core.config import Settings
from app.ports.llm import ModelCatalogProvider

router = APIRouter(tags=["models"])

Catalog = Annotated[ModelCatalogProvider, Depends(get_llm_provider)]


class ModelOut(BaseModel):
    name: str
    # Short name to show, if the provider gives one; requests use `name`.
    label: str | None
    size_bytes: int
    family: str | None
    parameter_size: str | None
    quantization: str | None
    remote: bool
    vision: bool
    provider: str


class UnavailableProviderOut(BaseModel):
    name: str
    message: str


class ModelsResponse(BaseModel):
    models: list[ModelOut]
    unavailable: list[UnavailableProviderOut]
    default_model: str | None


@router.get("/models")
async def list_models(
    llm: Catalog,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> ModelsResponse:
    """Ollama's models and every configured provider's, with DEFAULT_MODEL; a provider that fails
    goes in `unavailable`, with the reason.
    """
    catalog = await llm.catalog()
    return ModelsResponse(
        models=[
            ModelOut(
                name=m.name,
                label=m.label,
                size_bytes=m.size_bytes,
                family=m.family,
                parameter_size=m.parameter_size,
                quantization=m.quantization,
                remote=m.remote or not settings.is_local_model(m.name),
                vision=m.vision,
                provider=m.provider,
            )
            for m in catalog.models
        ],
        unavailable=[
            UnavailableProviderOut(name=p.name, message=p.message) for p in catalog.unavailable
        ],
        default_model=settings.default_model or None,
    )


class ModelsOnCpu(BaseModel):
    models: list[str]


@router.get("/models/on-cpu")
async def models_on_cpu(llm: Catalog) -> ModelsOnCpu:
    """Ollama's models in memory that don't use the GPU at all: usually it lost the card."""
    return ModelsOnCpu(models=await llm.models_on_cpu())
