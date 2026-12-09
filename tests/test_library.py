
import pytest
from PIL import Image

from sony_agent.imaging import grade
from sony_agent.library import Library


def test_grade_keeps_original_and_library_preferences(tmp_path):
    source = tmp_path / 'source.jpg'
    Image.new('RGB', (300, 200), '#68749c').save(source)
    original = source.read_bytes()
    lib = Library(tmp_path / 'data')
    photo = lib.add(source)
    graded = tmp_path / 'grade.jpg'
    grade(lib.path_for(photo['id']), graded, 'warm_film')
    assert source.read_bytes() == original
    assert graded.read_bytes() != original
    assert photo['metadata']['width'] == 300
    lib.update(photo['id'], rating=5, selected=True)
    assert Library(tmp_path / 'data').get(photo['id'])['rating'] == 5
    lib.save_state('preferences', {'notes': '喜欢低反差'})
    assert lib.state('preferences')['notes'] == '喜欢低反差'


def test_media_paths_cannot_escape(tmp_path):
    lib = Library(tmp_path / 'data')
    outside = tmp_path / 'private.txt'
    outside.write_text('secret')
    for name in ['../../private.txt', str(outside)]:
        with pytest.raises(KeyError):
            lib.media_path(name)
