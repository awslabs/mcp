"""Checks for unambiguous generated DynamoDB keys."""

import json
import pytest
import runpy
from awslabs.dynamodb_mcp_server.repo_generation_tool.generators.jinja2_generator import (
    Jinja2Generator,
)
from awslabs.dynamodb_mcp_server.repo_generation_tool.languages.python.base_repository import (
    ConfigurableEntity,
    EntityConfig,
)
from decimal import Decimal
from typing import Any


class KeyEntity(ConfigurableEntity):
    """Entity with separate partition and sort key fields."""

    user_id: str
    course_id: str
    lesson_id: str

    @classmethod
    def get_config(cls) -> EntityConfig:
        """Return key builders used by the test entity."""
        return EntityConfig(
            entity_type='PROGRESS',
            pk_fields=('user_id', 'course_id'),
            sk_fields=('lesson_id',),
            pk_builder=lambda entity: f'USER#{entity.user_id}#COURSE#{entity.course_id}',
            pk_lookup_builder=lambda user_id, course_id: f'USER#{user_id}#COURSE#{course_id}',
            sk_builder=lambda entity: f'PROGRESS#{entity.lesson_id}',
            sk_lookup_builder=lambda lesson_id: f'PROGRESS#{lesson_id}',
            prefix_builder=lambda **kwargs: 'PROGRESS#',
        )


@pytest.mark.unit
def test_key_builders_reject_delimiter_in_field_values():
    """Instance, lookup, and prefix builders reject supplied delimiters."""
    cases = [
        lambda: KeyEntity(user_id='a#b', course_id='math', lesson_id='one').pk(),
        lambda: KeyEntity(user_id='alice', course_id='math#2026', lesson_id='one').pk(),
        lambda: KeyEntity(user_id='alice', course_id='math', lesson_id='a#b').sk(),
        lambda: KeyEntity.build_pk_for_lookup('a#b', 'math'),
        lambda: KeyEntity.build_pk_for_lookup(user_id='alice', course_id='a#b'),
        lambda: KeyEntity.build_sk_for_lookup('a#b'),
        lambda: KeyEntity.build_sk_for_lookup(lesson_id='a#b'),
        lambda: KeyEntity.get_sk_prefix(lesson_id='a#b'),
    ]
    for build in cases:
        with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
            build()


@pytest.mark.unit
def test_key_builders_preserve_plain_and_numeric_values():
    """Literal template separators and numeric inputs remain usable."""
    entity = KeyEntity(user_id='alice', course_id='math', lesson_id='one')
    assert entity.pk() == 'USER#alice#COURSE#math'
    assert entity.sk() == 'PROGRESS#one'
    assert KeyEntity.build_pk_for_lookup('alice', 'math') == entity.pk()
    assert KeyEntity.build_sk_for_lookup(lesson_id='one') == entity.sk()
    assert KeyEntity.get_sk_prefix() == 'PROGRESS#'
    assert KeyEntity.get_sk_prefix(lesson_id='one') == 'PROGRESS#'
    assert KeyEntity.build_pk_for_lookup(1, Decimal('2.5')) == 'USER#1#COURSE#2.5'
    assert KeyEntity.build_sk_for_lookup(Decimal('3.5')) == 'PROGRESS#3.5'
    assert KeyEntity.get_sk_prefix(lesson_id=Decimal('3.5')) == 'PROGRESS#'

    class NumericEntity(ConfigurableEntity):
        number: Any
        other: Any

        @classmethod
        def get_config(cls) -> EntityConfig:
            return EntityConfig(
                entity_type='NUMBER',
                pk_fields=('number',),
                sk_fields=('other',),
                pk_builder=lambda entity: entity.number,
                pk_lookup_builder=lambda number: number,
                sk_builder=lambda entity: entity.other,
                sk_lookup_builder=lambda other: other,
            )

    numeric = NumericEntity(number=7, other=Decimal('3.5'))
    assert numeric.pk() == 7
    assert numeric.sk() == Decimal('3.5')
    assert NumericEntity.build_pk_for_lookup(7) == 7
    assert NumericEntity.build_sk_for_lookup(Decimal('3.5')) == Decimal('3.5')


@pytest.mark.unit
def test_generated_composite_key_rejects_colliding_inputs(tmp_path, monkeypatch):
    """Different field pairs cannot produce the same generated partition key."""
    schema = {
        'tables': [
            {
                'table_config': {
                    'table_name': 'TestTable',
                    'partition_key': 'pk',
                    'sort_key': 'sk',
                },
                'entities': {
                    'Progress': {
                        'entity_type': 'PROGRESS',
                        'pk_template': 'USER#{user_id}#COURSE#{course_id}',
                        'sk_template': 'PROGRESS#{lesson_id}',
                        'fields': [
                            {'name': name, 'type': 'string', 'required': True}
                            for name in ('user_id', 'course_id', 'lesson_id')
                        ],
                        'access_patterns': [],
                        'gsi_mappings': [
                            {
                                'name': 'GSI1',
                                'pk_template': 'USER#{user_id}#COURSE#{course_id}',
                                'sk_template': 'LESSON#{lesson_id}',
                            }
                        ],
                    }
                },
                'gsi_list': [{'name': 'GSI1', 'partition_key': 'gsi_pk', 'sort_key': 'gsi_sk'}],
            }
        ]
    }
    schema_file = tmp_path / 'schema.json'
    schema_file.write_text(json.dumps(schema))
    output_dir = tmp_path / 'generated'
    Jinja2Generator(str(schema_file)).generate_all(str(output_dir))
    monkeypatch.syspath_prepend(str(output_dir))
    progress = runpy.run_path(str(output_dir / 'entities.py'))['Progress']

    assert progress.build_pk_for_lookup('alice', 'math') == 'USER#alice#COURSE#math'
    assert progress(user_id='alice', course_id='math', lesson_id='one').pk() == (
        'USER#alice#COURSE#math'
    )
    assert progress.build_gsi_pk_for_lookup_gsi1('alice', 'math') == 'USER#alice#COURSE#math'
    assert progress.build_gsi_sk_for_lookup_gsi1('one') == 'LESSON#one'
    assert progress(user_id='alice', course_id='math', lesson_id='one').build_gsi_pk_gsi1() == (
        'USER#alice#COURSE#math'
    )
    assert progress.get_gsi_sk_prefix_gsi1() == 'LESSON#'
    for user_id, course_id in (
        ('alice', 'math#COURSE#2026'),
        ('alice#COURSE#math', '2026'),
    ):
        with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
            progress.build_pk_for_lookup(user_id, course_id)
        with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
            progress(user_id=user_id, course_id=course_id, lesson_id='one').pk()
        with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
            progress.build_gsi_pk_for_lookup_gsi1(user_id, course_id)
        with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
            progress(user_id=user_id, course_id=course_id, lesson_id='one').build_gsi_pk_gsi1()
    with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
        progress.build_gsi_sk_for_lookup_gsi1('one#two')
    with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
        progress(user_id='alice', course_id='math', lesson_id='one#two').build_gsi_sk_gsi1()
