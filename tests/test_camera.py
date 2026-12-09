import io

import pytest
from PIL import Image

from sony_agent.camera import Camera, CameraError, parse_config, parse_summary, validate_value

CONFIG = '''/main/imgsettings/iso
Label: ISO Speed
Readonly: 0
Type: RADIO
Current: 100
Choice: 0 100
Choice: 1 200
Choice: 2 Auto
END
/main/status/batterylevel
Label: Battery
Readonly: 1
Type: TEXT
Current: 79%
END
'''


def test_options_keep_actual_camera_values():
    props = parse_config(CONFIG)
    assert props['iso']['choices'] == ['100', '200', 'Auto']
    assert props['batterylevel']['readonly'] is True
    assert props['iso']['path'] == '/main/imgsettings/iso'


def test_refuse_unsupported_or_readonly_setting():
    props = parse_config(CONFIG)
    with pytest.raises(CameraError):
        validate_value(props['iso'], '64000')
    with pytest.raises(CameraError):
        validate_value(props['batterylevel'], '100%')
    assert validate_value(props['iso'], '200') == '200'


def test_range_rejects_nan_and_off_grid():
    prop = {'readonly': False, 'type': 'RANGE', 'min': 0, 'max': 10, 'step': 2}
    for value in ['nan', 'inf', '3', '11']:
        with pytest.raises(CameraError):
            validate_value(prop, value)
    assert validate_value(prop, '4') == '4'


def test_sony_summary_handles_empty_format_sections_and_indented_version():
    fields = parse_summary('Manufacturer: Sony Corporation\nModel: ILCE-7CM2\n  Version: 2.00\nCapture Formats: \n')
    assert fields['Model'] == 'ILCE-7CM2'
    assert fields['Version'] == '2.00'


def test_preview_uses_binary_stream_and_never_releases_shutter(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    Image.new('RGB', (160, 90), '#687984').save(buffer, 'JPEG')
    camera = Camera(tmp_path, 'gphoto2')
    camera.identity = {'model': 'ILCE-7CM2'}
    commands = []

    def run(args, **kwargs):
        commands.append(args)
        assert kwargs['binary'] is True
        return buffer.getvalue()
    monkeypatch.setattr(camera, '_run', run)
    assert camera.preview().read_bytes() == buffer.getvalue()
    assert commands == [['--stdout', '--capture-preview']]


def test_unbounded_hardware_drive_modes_are_refused_before_shutter(tmp_path, monkeypatch):
    camera = Camera(tmp_path, 'gphoto2')
    camera.identity = {'model': 'ILCE-7CM2'}
    for props in [{'drive_mode': {'current': 'Continuous Shooting Hi+'}},
                  {'shutter': {'current': 'Bulb'}}]:
        monkeypatch.setattr(camera, 'settings', lambda refresh=False, p=props: p)
        with pytest.raises(CameraError):
            camera.capture(tmp_path / 'never-fired')
        assert not (tmp_path / 'never-fired').exists()
