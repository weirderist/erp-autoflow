from erpflow import winquiet


def test_children_start_without_a_window_unless_the_caller_chose_otherwise():
    assert winquiet.quiet_flags(0) == winquiet.CREATE_NO_WINDOW
    assert winquiet.quiet_flags(0x200) == 0x200 | winquiet.CREATE_NO_WINDOW
    assert winquiet.quiet_flags(0x8) == 0x8                       # detached on purpose: left alone


def test_it_changes_nothing_off_windows():
    import os
    if os.name != "nt":
        assert winquiet.install() is False
