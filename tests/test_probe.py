"""NPU id selection follows the DCMI card, not a fixed 16×64 GB shape."""

from lmcat.hbmm.probe import npu_device_ids


def test_a2_card_has_one_npu_and_skips_the_mcu():
    assert npu_device_ids(device_id_max=1, device_num=2) == [0]


def test_a3_card_has_two_npus():
    assert npu_device_ids(device_id_max=2, device_num=2) == [0, 1]


def test_missing_device_id_max_uses_the_device_count():
    assert npu_device_ids(device_num=1) == [0]
    assert npu_device_ids(device_id_max=0, device_num=4) == [0, 1, 2, 3]


def test_unknown_card_yields_no_devices():
    assert npu_device_ids() == []
    assert npu_device_ids(device_id_max=0, device_num=0) == []


def test_device_count_is_capped():
    assert npu_device_ids(device_id_max=32) == list(range(8))
