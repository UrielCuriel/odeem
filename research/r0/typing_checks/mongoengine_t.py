from typing import assert_type

import mongoengine as me


class Meta(me.EmbeddedDocument):
    source = me.StringField(default="web")


class Note(me.Document):
    title = me.StringField(required=True)
    rating = me.IntField(default=0)
    info = me.EmbeddedDocumentField(Meta)


def f(n: Note) -> None:
    Note.objects(title="a")  # T1 ok
    Note.objects(titel="a")  # T2 error
    Note.objects(rating__gt="x")  # T3 error
    Note.objects.update(set__rating="x")  # T4 error
    assert_type(Note.objects(title="a").first(), Note | None)  # T5 ok
    assert_type(n.title, str)  # T6 ok
    Note(title=1)  # T7 error
    Note.objects(info__sourze="a")  # T9 error
    Note.objects.order_by("-title")  # T10 ok
    Note.objects.update(set__title="b")  # T11 ok
    Note.objects(rating="x")  # T12 error
    Note(title="a")  # T13 ok
