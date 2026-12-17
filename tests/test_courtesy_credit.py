"""The description itself must end with a courtesy line for the original creator, even when trimmed."""
from shorts_creator import metadata, youtube, daily_drive

SRC = {"source_video_id": "dQw4w9wgXcQ", "source_title": "How Bees Talk", "source_channel": "Nature Lab",
       "source_url": "https://www.youtube.com/watch?v=dQw4w9wgXcQ", "source_license": "creativeCommon"}
LINE = 'Courtesy: "How Bees Talk" by Nature Lab (CC BY) https://youtu.be/dQw4w9wgXcQ'


def test_credit_appended_to_description_body():
    d = metadata.ensure_attribution("Bees dance to share directions.", SRC)
    assert d == "Bees dance to share directions.\n\n" + LINE


def test_long_ai_text_is_trimmed_never_the_credit():
    d = metadata.ensure_attribution("word " * 3000, SRC)
    assert len(d) <= metadata.MAX_DESCRIPTION and d.endswith(LINE)
    m = metadata.normalize({"title": "t", "description": "x" * 9000, **SRC})
    assert m["description"].endswith(LINE) and len(m["description"]) <= metadata.MAX_DESCRIPTION


def test_old_source_line_replaced_not_duplicated():
    old = 'Hi\n\nSource: "How Bees Talk" by Nature Lab (CC BY) https://www.youtube.com/watch?v=dQw4w9wgXcQ'
    d = metadata.ensure_attribution(old, SRC)
    assert d == "Hi\n\n" + LINE
    assert metadata.ensure_attribution(d, SRC) == d   # idempotent


def test_youtube_upload_description_keeps_credit_within_5000():
    meta = {"title": "t", "description": "y " * 4000, "hashtags": ["#bees", "#shorts"], **SRC}
    desc = youtube.video_body(meta)["snippet"]["description"]
    assert LINE in desc and len(desc) <= 4900
    assert desc.index(LINE) < desc.index("#bees")   # credit right after the body, hashtags last


def test_details_txt_description_has_credit():
    video = {"id": "dQw4w9wgXcQ", "title": "How Bees Talk", "channel": "Nature Lab",
             "url": "https://www.youtube.com/watch?v=dQw4w9wgXcQ", "license": "creativeCommon"}
    txt = daily_drive.details_text(1, {"title": "Bees", "description": "z" * 6000, "hashtags": ["#bees"]},
                                   {"start": 1, "end": 30}, video)
    body = txt.split("Description", 1)[1].split("\nHashtags:", 1)[0]
    assert LINE in body
