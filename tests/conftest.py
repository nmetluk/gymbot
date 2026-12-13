from gymbot.runtime import create_event_loop


def pytest_asyncio_loop_factories(config, item):
    # pytest-asyncio 1.5+: та же фабрика, что и у CLI, включая PG-интеграцию.
    return {"gymbot": create_event_loop}
