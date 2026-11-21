"""Replaceable LPG persistence. Selecting an adapter never initializes a graph."""


def connect(url, name, *, backend="falkordb", **options):
    if backend == "falkordb":
        from .falkor import FalkorGraph

        return FalkorGraph(url, name, **options)
    if backend == "neo4j":
        from .neo4j import Neo4jGraph

        return Neo4jGraph(url, name, **options)
    raise ValueError("Unknown graph backend; supply your own graph adapter")
