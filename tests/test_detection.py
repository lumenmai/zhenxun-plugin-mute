from types import SimpleNamespace

import pytest


def _manager(*, count: int = 3, window: int = 10, duration: int = 30):
    from mute._data_source import GroupData, MuteManage

    manager = MuteManage.__new__(MuteManage)
    manager._group_data = {
        "group": GroupData(count=count, time=window, duration=duration)
    }
    return manager


def test_different_images_share_the_same_spam_signature():
    from mute.mute_message import _normalize_raw_segment

    first = SimpleNamespace(type="image", data={"file": "first.jpg"})
    second = SimpleNamespace(type="image", data={"file": "second.jpg"})

    assert _normalize_raw_segment(first) == "[image]"
    assert _normalize_raw_segment(second) == "[image]"


def test_replayed_messages_outside_window_are_not_counted():
    manager = _manager()

    for _ in range(10):
        assert (
            manager.add_message(
                "user",
                "group",
                "same message",
                event_time=100.0,
                received_time=120.0,
            )
            == 0
        )

    assert manager._group_data["group"].message_data == {}


def test_identical_live_messages_still_trigger_mute():
    manager = _manager()

    for timestamp in (100.0, 101.0, 102.0):
        assert (
            manager.add_message(
                "user",
                "group",
                "same message",
                event_time=timestamp,
                received_time=timestamp,
            )
            == 0
        )

    assert (
        manager.add_message(
            "user",
            "group",
            "same message",
            event_time=103.0,
            received_time=103.0,
        )
        == 30
    )


def test_similar_but_different_messages_do_not_share_a_counter():
    manager = _manager(count=1)

    assert (
        manager.add_message(
            "user",
            "group",
            "月消息统计",
            event_time=100.0,
            received_time=100.0,
        )
        == 0
    )
    assert (
        manager.add_message(
            "user",
            "group",
            "请执行月消息统计",
            event_time=101.0,
            received_time=101.0,
        )
        == 0
    )


@pytest.mark.asyncio
async def test_queued_live_events_use_ingress_received_time(mocker):
    from mute import mute_message

    manager = _manager(count=3, window=10, duration=30)
    mocker.patch.object(mute_message, "mute_manage", manager)
    mocker.patch.object(
        mute_message.BanConsole,
        "is_ban",
        new=mocker.AsyncMock(return_value=False),
    )
    mocker.patch.object(mute_message, "_build_mute_message", return_value="[image]")
    limiter = mocker.MagicMock()
    limiter.check.return_value = True
    mocker.patch.object(mute_message, "_flmt", limiter)
    store = mocker.MagicMock()
    store.get_next_count = mocker.AsyncMock(return_value=1)
    store.record_count = mocker.AsyncMock()
    mocker.patch.object(mute_message, "_get_penalty_store", return_value=store)
    mocker.patch.object(
        mute_message,
        "current_penalty_period",
        return_value="2026-12-04",
    )
    ban_user = mocker.patch.object(
        mute_message.PlatformUtils,
        "ban_user",
        new=mocker.AsyncMock(),
    )
    built_message = mocker.MagicMock()
    built_message.send = mocker.AsyncMock()
    mocker.patch.object(
        mute_message.MessageUtils,
        "build_message",
        return_value=built_message,
    )

    class _DummyEvent:
        def __init__(self, ts: float):
            self.time = ts

        def get_type(self) -> str:
            return "message"

    bot = mocker.MagicMock()
    session = SimpleNamespace(id1="10001", id2="group")
    message = mocker.MagicMock()

    events = [_DummyEvent(100.0 + i) for i in range(4)]
    for ev in events:
        mocker.patch.object(mute_message.time, "time", return_value=ev.time + 0.5)
        await mute_message._record_message_received_time(ev)

    mocker.patch.object(mute_message.time, "time", return_value=135.0)
    for ev in events:
        await mute_message._(bot, ev, session, message)

    ban_user.assert_awaited_once_with(bot, "10001", "group", 30)


@pytest.mark.asyncio
async def test_replayed_events_with_stale_ingress_time_still_ignored(mocker):
    from mute import mute_message

    manager = _manager(count=3, window=10, duration=30)
    mocker.patch.object(mute_message, "mute_manage", manager)
    mocker.patch.object(
        mute_message.BanConsole,
        "is_ban",
        new=mocker.AsyncMock(return_value=False),
    )
    mocker.patch.object(mute_message, "_build_mute_message", return_value="[image]")
    ban_user = mocker.patch.object(
        mute_message.PlatformUtils,
        "ban_user",
        new=mocker.AsyncMock(),
    )

    class _DummyEvent:
        def __init__(self, ts: float):
            self.time = ts

        def get_type(self) -> str:
            return "message"

    bot = mocker.MagicMock()
    session = SimpleNamespace(id1="10001", id2="group")
    message = mocker.MagicMock()

    events = [_DummyEvent(100.0 + i) for i in range(4)]
    for ev in events:
        mocker.patch.object(mute_message.time, "time", return_value=125.0)
        await mute_message._record_message_received_time(ev)
        await mute_message._(bot, ev, session, message)

    ban_user.assert_not_awaited()


def test_should_check_mute_skips_private_and_disabled_groups(mocker):
    from mute import mute_message

    manager = _manager(count=3, window=10, duration=30)
    manager._group_data["disabled"] = manager._group_data["group"].model_copy(
        update={"duration": 0}
    )
    mocker.patch.object(mute_message, "mute_manage", manager)

    assert (
        mute_message._should_check_mute(
            SimpleNamespace(group_id=None, message_type="private")
        )
        is False
    )
    assert (
        mute_message._should_check_mute(
            SimpleNamespace(group_id="disabled", message_type="group")
        )
        is False
    )
    assert (
        mute_message._should_check_mute(
            SimpleNamespace(group_id="group", message_type="group")
        )
        is True
    )


def test_out_of_order_messages_within_window_still_trigger_mute():
    manager = _manager(count=3, window=10, duration=30)

    assert (
        manager.add_message(
            "user", "group", "[image]", event_time=100.0, received_time=100.0
        )
        == 0
    )
    assert (
        manager.add_message(
            "user", "group", "[image]", event_time=102.0, received_time=102.0
        )
        == 0
    )
    assert (
        manager.add_message(
            "user", "group", "[image]", event_time=101.0, received_time=102.5
        )
        == 0
    )
    assert (
        manager.add_message(
            "user", "group", "[image]", event_time=103.0, received_time=103.0
        )
        == 30
    )
