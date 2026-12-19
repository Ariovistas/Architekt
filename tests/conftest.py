import copy
import uuid

import pytest

from architekt.catalog import load_catalog
from architekt.graph import parse_graph
from architekt.templates import load_template


@pytest.fixture(scope="session")
def catalog():
    return load_catalog()


def nid():
    return str(uuid.uuid4())


def template_graph(name):
    return copy.deepcopy(load_template(name)["graph"])


def by_name(doc, name):
    return next(n for n in doc["nodes"] if n["name"] == name)


def node(kind, name, **props):
    return {"id": nid(), "kind": kind, "name": name, "properties": props}


def edge(kind, src, dst):
    return {"id": nid(), "kind": kind, "source": src["id"], "target": dst["id"], "properties": {}}


def graph(nodes, edges=(), requirements=(), scenarios=()):
    return {"schema_version": 1, "nodes": list(nodes), "edges": list(edges),
            "requirements": list(requirements), "scenarios": list(scenarios)}


@pytest.fixture
def parse(catalog):
    return lambda doc: parse_graph(doc, catalog)
