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
    # The prefix builder ignores lesson_id, so a delimiter in it cannot collide.
    assert KeyEntity.get_sk_prefix(lesson_id='a#b') == 'PROGRESS#'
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
    # A single field behind a static prefix cannot collide, so it is not checked.
    assert progress.build_gsi_sk_for_lookup_gsi1('one#two') == 'LESSON#one#two'
    assert progress(user_id='alice', course_id='math', lesson_id='one#two').sk() == (
        'PROGRESS#one#two'
    )


def _generate(tmp_path, monkeypatch, tables):
    """Generate a data access layer for the given tables and return its entities module."""
    schema_file = tmp_path / 'schema.json'
    schema_file.write_text(json.dumps({'tables': tables}))
    output_dir = tmp_path / 'generated'
    Jinja2Generator(str(schema_file)).generate_all(str(output_dir))
    monkeypatch.syspath_prepend(str(output_dir))
    return runpy.run_path(str(output_dir / 'entities.py'))


def _entity(entity_type, pk_template, sk_template, field_names, gsi_mappings=()):
    config = {
        'entity_type': entity_type,
        'pk_template': pk_template,
        'fields': [{'name': name, 'type': 'string', 'required': True} for name in field_names],
        'access_patterns': [],
        'gsi_mappings': list(gsi_mappings),
    }
    if sk_template is not None:
        config['sk_template'] = sk_template
    return config


@pytest.mark.unit
def test_gsi_attributes_stored_as_their_own_attribute_are_not_checked(tmp_path, monkeypatch):
    """Multi-attribute GSI keys and bare {field} GSI templates cannot collide."""
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {
                    'table_name': 'Warehouses',
                    'partition_key': 'warehouse_id',
                    'sort_key': 'sort_key',
                },
                'gsi_list': [
                    {
                        'name': 'ProductsByCategory',
                        'partition_key': 'city',
                        'sort_key': ['category', 'sort_key'],
                    },
                    {'name': 'WarehousesByName', 'partition_key': 'city', 'sort_key': 'name'},
                ],
                'entities': {
                    'Product': _entity(
                        'PRODUCT',
                        '{warehouse_id}',
                        'MENU#{category}#{product_id}',
                        ('warehouse_id', 'city', 'category', 'product_id', 'sort_key'),
                        [
                            {
                                'name': 'ProductsByCategory',
                                'pk_template': '{city}',
                                'sk_template': ['{category}', '{sort_key}'],
                            }
                        ],
                    ),
                    'WarehouseProfile': _entity(
                        'PROFILE',
                        '{warehouse_id}',
                        'PROFILE',
                        ('warehouse_id', 'city', 'name'),
                        [
                            {
                                'name': 'WarehousesByName',
                                'pk_template': '{city}',
                                'sk_template': '{name}',
                            }
                        ],
                    ),
                },
            }
        ],
    )
    product = entities['Product'](
        warehouse_id='w1', city='Pune', category='tea', product_id='p1', sort_key='MENU#tea#p1'
    )
    assert product.build_gsi_sk_products_by_category() == ('tea', 'MENU#tea#p1')
    assert entities['Product'].build_gsi_sk_for_lookup_products_by_category(
        'tea', 'MENU#tea#p1'
    ) == ('tea', 'MENU#tea#p1')
    profile = entities['WarehouseProfile'](warehouse_id='w1', city='Pune', name='Warehouse #5')
    assert profile.build_gsi_sk_warehouses_by_name() == 'Warehouse #5'
    assert (
        entities['WarehouseProfile'].build_gsi_sk_for_lookup_warehouses_by_name('Warehouse #5')
        == 'Warehouse #5'
    )
    # The main-table sort key still joins two fields, so it is still checked.
    with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
        entities['Product'](
            warehouse_id='w1', city='Pune', category='a#b', product_id='p1', sort_key='x'
        ).sk()


@pytest.mark.unit
def test_delimiter_is_taken_from_the_template(tmp_path, monkeypatch):
    """A template joined with another separator rejects that separator, not '#'."""
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {'table_name': 'Pipes', 'partition_key': 'pk'},
                'entities': {'Pipe': _entity('PIPE', '{a}|{b}', None, ('a', 'b'))},
            }
        ],
    )
    pipe = entities['Pipe']
    assert pipe(a='x#1', b='y').pk() == 'x#1|y'
    for a, b in (('p1|x', 'c1'), ('p1', 'x|c1')):
        with pytest.raises(ValueError, match="Key field values cannot contain '\\|'"):
            pipe(a=a, b=b).pk()
        with pytest.raises(ValueError, match="Key field values cannot contain '\\|'"):
            pipe.build_pk_for_lookup(a, b)


@pytest.mark.unit
def test_bare_keys_checked_only_when_entities_share_a_table(tmp_path, monkeypatch):
    """A bare {field} key cannot collide alone, but can with another entity in its table."""
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {'table_name': 'Recipients', 'partition_key': 'recipient_id'},
                'entities': {
                    'Recipient': _entity('RECIPIENT', '{recipient_id}', None, ('recipient_id',))
                },
            },
            {
                'table_config': {'table_name': 'Shared', 'partition_key': 'pk', 'sort_key': 'sk'},
                'entities': {
                    'Account': _entity('ACCOUNT', '{account_id}', 'ACCOUNT', ('account_id',)),
                    'Order': _entity('ORDER', 'ORDER#{order_id}', 'ACCOUNT', ('order_id',)),
                },
            },
        ],
    )
    assert entities['Recipient'](recipient_id='r#1').pk() == 'r#1'
    assert entities['Recipient'].build_pk_for_lookup('r#1') == 'r#1'
    # account_id='ORDER#1' would overwrite Order(order_id='1').
    with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
        entities['Account'](account_id='ORDER#1').pk()
    assert entities['Order'](order_id='1').pk() == 'ORDER#1'


@pytest.mark.unit
def test_shared_table_checks_only_keys_that_can_collide(tmp_path, monkeypatch):
    """Delimiters come from the same key position, and distinct prefixes are skipped."""
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {'table_name': 'Social', 'partition_key': 'pk', 'sort_key': 'sk'},
                'entities': {
                    'Profile': _entity('PROFILE', '{user_id}', 'PROFILE', ('user_id',)),
                    'Follow': _entity(
                        'FOLLOW', '{user_id}', 'FOLLOW#{follower_id}', ('user_id', 'follower_id')
                    ),
                    'Comment': _entity(
                        'COMMENT',
                        '{user_id}',
                        'COMMENT#{post_id}#{comment_id}',
                        ('user_id', 'post_id', 'comment_id'),
                    ),
                },
            }
        ],
    )
    # '#' appears only in sort key templates, so it cannot make partition keys collide.
    assert entities['Profile'](user_id='a#b').pk() == 'a#b'
    # FOLLOW# cannot match PROFILE or COMMENT#..., so a one-field sort key is safe.
    assert entities['Follow'](user_id='u', follower_id='a#b').sk() == 'FOLLOW#a#b'
    # Two fields in one sort key are still checked.
    with pytest.raises(ValueError, match="Key field values cannot contain '#'"):
        entities['Comment'](user_id='u', post_id='p#x', comment_id='c').sk()


@pytest.mark.unit
def test_shared_table_skips_entities_whose_sort_keys_cannot_match(tmp_path, monkeypatch):
    """A shared pk template is safe when the sort keys can never render the same text."""
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {'table_name': 'Users', 'partition_key': 'pk', 'sort_key': 'sk'},
                'entities': {
                    'User': _entity('USER', 'USER#{user_id}', 'PROFILE', ('user_id',)),
                    'UserAddress': _entity(
                        'ADDRESS',
                        'USER#{user_id}',
                        'ADDRESS#{address_id}',
                        ('user_id', 'address_id'),
                    ),
                },
            }
        ],
    )
    assert entities['User'].build_pk_for_lookup('a#b') == 'USER#a#b'
    assert entities['UserAddress'](user_id='a#b', address_id='x').pk() == 'USER#a#b'


@pytest.mark.unit
def test_fixed_sort_key_cannot_match_longer_prefix(tmp_path, monkeypatch):
    """A fixed sort key 'ITEM' can never equal one starting 'ITEM#', so no check."""
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {'table_name': 'Items', 'partition_key': 'pk', 'sort_key': 'sk'},
                'entities': {
                    'Item': _entity('ITEM', '{id}', 'ITEM', ('id',)),
                    'Part': _entity(
                        'PART', 'ORDER#{order_id}', 'ITEM#{part}', ('order_id', 'part')
                    ),
                },
            }
        ],
    )
    assert entities['Item'](id='ORDER#1').pk() == 'ORDER#1'


@pytest.mark.unit
def test_numeric_values_are_checked_as_rendered(tmp_path, monkeypatch):
    """Decimal('1.2') renders a '.' delimiter, so it is rejected like the string '1.2'."""
    schema = _entity('POINT', '{a}.{b}', None, ('a', 'b'))
    for field in schema['fields']:
        field['type'] = 'decimal'
    entities = _generate(
        tmp_path,
        monkeypatch,
        [
            {
                'table_config': {'table_name': 'Points', 'partition_key': 'pk'},
                'entities': {'Point': schema},
            }
        ],
    )
    point = entities['Point']
    assert point(a=Decimal('1'), b=Decimal('2')).pk() == '1.2'
    for a, b in ((Decimal('1.2'), Decimal('3')), (Decimal('1'), Decimal('2.3'))):
        with pytest.raises(ValueError, match="Key field values cannot contain '\\.'"):
            point(a=a, b=b).pk()
        with pytest.raises(ValueError, match="Key field values cannot contain '\\.'"):
            point.build_pk_for_lookup(a, b)


@pytest.mark.unit
def test_reject_key_delimiter_names_every_delimiter():
    """The error lists each delimiter a value must not contain."""
    from awslabs.dynamodb_mcp_server.repo_generation_tool.languages.python.base_repository import (
        _reject_key_delimiter,
    )

    _reject_key_delimiter(['a#b'], '')
    with pytest.raises(ValueError, match="cannot contain '#', '\\|'"):
        _reject_key_delimiter(['a|b'], '#|')
