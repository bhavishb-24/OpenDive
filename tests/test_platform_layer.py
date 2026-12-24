import pytest

from opendive.platforms import PlatformNotReady, REQUIRED, load, missing, platform_name


def test_platform_names():
    assert platform_name("linux") == "linux"
    assert platform_name("win32") == "windows"
    assert platform_name("darwin") == "macos"
    with pytest.raises(PlatformNotReady):
        platform_name("sunos5")


def test_linux_is_complete():
    mod = load("linux")
    assert missing(mod) == []
    assert callable(mod.make_capture_backend) and callable(mod.open_target)


@pytest.mark.parametrize("name", ["windows", "macos"])
def test_ports_expose_contract_and_fail_clearly(name):
    mod = load(name)
    assert missing(mod) == []
    with pytest.raises(PlatformNotReady):
        mod.make_input_backend()
    with pytest.raises(PlatformNotReady):
        mod.OverlayHost()
    assert len(REQUIRED) == 9
