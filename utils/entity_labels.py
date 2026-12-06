"""Short display labels for entities (2026-12-06).

Used wherever an entity name is shown as a count label (badges, pills,
dashboard split). Only the label changes: filters, links and stored
values keep the full entity name.
"""

ENTITY_LABELS = {
    "oxypc computers": "OxyPC",
    "oxypc computer": "OxyPC",
    "renew circuits": "Renew",
    "deshwal": "Deshwal",
}


def entity_label(name):
    """'OxyPC Computers' -> 'OxyPC'; any other entity is shown as stored."""
    n = (name or "").strip()
    return ENTITY_LABELS.get(n.lower(), n)
