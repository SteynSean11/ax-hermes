"""Regression tests for xAI provider label disambiguation.

``get_label("xai")`` comes from the models.dev catalog, which is live external data (and was
renamed to "SpaceXSI" there), so these tests feed ``get_label`` a fixed catalog and assert the
contract that must hold whatever the catalog calls the provider: the OAuth provider keeps its own
label, and the model picker can tell it apart from the API-key provider.
"""

import pytest

from hermes_cli.providers import get_label

OAUTH_LABEL = "xAI Grok OAuth (SuperGrok / Premium+)"


def _catalog(monkeypatch, xai_name):
    """Serve a fixed models.dev catalog; ``xai_name=None`` means xai is absent from it."""
    data = {} if xai_name is None else {"xai": {"name": xai_name, "env": ["XAI_API_KEY"]}}
    monkeypatch.setattr("agent.models_dev.fetch_models_dev", lambda: data)


@pytest.mark.parametrize("catalog_name", ["xAI", "SpaceXSI", None])
def test_xai_oauth_provider_label_is_not_collapsed_to_api_key_label(monkeypatch, catalog_name):
    """The model picker must distinguish xAI API-key and OAuth providers."""
    _catalog(monkeypatch, catalog_name)

    assert get_label("xai-oauth") == OAUTH_LABEL
    assert get_label("grok-oauth") == OAUTH_LABEL
    assert get_label("xai") != get_label("xai-oauth")


@pytest.mark.parametrize("catalog_name", ["xAI", "SpaceXSI"])
def test_xai_api_key_label_follows_the_catalog(monkeypatch, catalog_name):
    """The API-key provider's label is the catalog's name for it, not a hard-coded string."""
    _catalog(monkeypatch, catalog_name)

    assert get_label("xai") == catalog_name
