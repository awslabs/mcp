# Auto-generated entities
from __future__ import annotations

from base_repository import ConfigurableEntity, EntityConfig, KeyType, _reject_key_delimiter


# User Entity Configuration
USER_CONFIG = EntityConfig(
    entity_type='USER',
    pk_fields=('user_id',),
    sk_fields=(),
    pk_builder=lambda entity: f'USER#{entity.user_id}',
    pk_lookup_builder=lambda user_id: f'USER#{user_id}',
    sk_builder=lambda entity: 'PROFILE',
    sk_lookup_builder=lambda: 'PROFILE',
    prefix_builder=lambda **kwargs: 'USER#',
)


class User(ConfigurableEntity):
    user_id: str
    email: str
    status: str
    last_active: str
    country: str
    city: str
    signup_date: str
    engagement_level: str
    session_count: int
    age_group: str
    total_sessions: int = None
    last_purchase_date: str = None

    @classmethod
    def get_config(cls) -> EntityConfig:
        return USER_CONFIG

    # GSI Key Builder Class Methods

    @classmethod
    def build_gsi_pk_for_lookup_status_index(cls, status) -> KeyType:
        """Build GSI partition key for StatusIndex lookup operations"""
        _reject_key_delimiter((status,))
        return f'STATUS#{status}'

    @classmethod
    def build_gsi_sk_for_lookup_status_index(cls, last_active) -> KeyType:
        """Build GSI sort key for StatusIndex lookup operations"""
        _reject_key_delimiter((last_active,))
        return f'{last_active}'

    @classmethod
    def build_gsi_pk_for_lookup_location_index(cls, country) -> KeyType:
        """Build GSI partition key for LocationIndex lookup operations"""
        _reject_key_delimiter((country,))
        return f'COUNTRY#{country}'

    @classmethod
    def build_gsi_sk_for_lookup_location_index(cls, city) -> KeyType:
        """Build GSI sort key for LocationIndex lookup operations"""
        _reject_key_delimiter((city,))
        return f'CITY#{city}'

    @classmethod
    def build_gsi_pk_for_lookup_engagement_index(cls, engagement_level) -> KeyType:
        """Build GSI partition key for EngagementIndex lookup operations"""
        _reject_key_delimiter((engagement_level,))
        return f'ENGAGEMENT#{engagement_level}'

    @classmethod
    def build_gsi_sk_for_lookup_engagement_index(cls, session_count) -> KeyType:
        """Build GSI sort key for EngagementIndex lookup operations"""
        _reject_key_delimiter((session_count,))
        return session_count

    @classmethod
    def build_gsi_pk_for_lookup_age_group_index(cls, age_group) -> KeyType:
        """Build GSI partition key for AgeGroupIndex lookup operations"""
        _reject_key_delimiter((age_group,))
        return f'AGE_GROUP#{age_group}'

    @classmethod
    def build_gsi_sk_for_lookup_age_group_index(cls, signup_date) -> KeyType:
        """Build GSI sort key for AgeGroupIndex lookup operations"""
        _reject_key_delimiter((signup_date,))
        return f'{signup_date}'

    # GSI Key Builder Instance Methods

    def build_gsi_pk_status_index(self) -> KeyType:
        """Build GSI partition key for StatusIndex from entity instance"""
        _reject_key_delimiter((self.status,))
        return f'STATUS#{self.status}'

    def build_gsi_sk_status_index(self) -> KeyType:
        """Build GSI sort key for StatusIndex from entity instance"""
        _reject_key_delimiter((self.last_active,))
        return f'{self.last_active}'

    def build_gsi_pk_location_index(self) -> KeyType:
        """Build GSI partition key for LocationIndex from entity instance"""
        _reject_key_delimiter((self.country,))
        return f'COUNTRY#{self.country}'

    def build_gsi_sk_location_index(self) -> KeyType:
        """Build GSI sort key for LocationIndex from entity instance"""
        _reject_key_delimiter((self.city,))
        return f'CITY#{self.city}'

    def build_gsi_pk_engagement_index(self) -> KeyType:
        """Build GSI partition key for EngagementIndex from entity instance"""
        _reject_key_delimiter((self.engagement_level,))
        return f'ENGAGEMENT#{self.engagement_level}'

    def build_gsi_sk_engagement_index(self) -> KeyType:
        """Build GSI sort key for EngagementIndex from entity instance"""
        _reject_key_delimiter((self.session_count,))
        return self.session_count

    def build_gsi_pk_age_group_index(self) -> KeyType:
        """Build GSI partition key for AgeGroupIndex from entity instance"""
        _reject_key_delimiter((self.age_group,))
        return f'AGE_GROUP#{self.age_group}'

    def build_gsi_sk_age_group_index(self) -> KeyType:
        """Build GSI sort key for AgeGroupIndex from entity instance"""
        _reject_key_delimiter((self.signup_date,))
        return f'{self.signup_date}'

    # GSI Prefix Helper Methods

    @classmethod
    def get_gsi_pk_prefix_status_index(cls) -> str:
        """Get GSI partition key prefix for StatusIndex query operations"""
        return 'STATUS#'

    @classmethod
    def get_gsi_sk_prefix_status_index(cls) -> str:
        """Get GSI sort key prefix for StatusIndex query operations"""
        return ''

    @classmethod
    def get_gsi_pk_prefix_location_index(cls) -> str:
        """Get GSI partition key prefix for LocationIndex query operations"""
        return 'COUNTRY#'

    @classmethod
    def get_gsi_sk_prefix_location_index(cls) -> str:
        """Get GSI sort key prefix for LocationIndex query operations"""
        return 'CITY#'

    @classmethod
    def get_gsi_pk_prefix_engagement_index(cls) -> str:
        """Get GSI partition key prefix for EngagementIndex query operations"""
        return 'ENGAGEMENT#'

    @classmethod
    def get_gsi_sk_prefix_engagement_index(cls) -> str:
        """Get GSI sort key prefix for EngagementIndex query operations"""
        return ''

    @classmethod
    def get_gsi_pk_prefix_age_group_index(cls) -> str:
        """Get GSI partition key prefix for AgeGroupIndex query operations"""
        return 'AGE_GROUP#'

    @classmethod
    def get_gsi_sk_prefix_age_group_index(cls) -> str:
        """Get GSI sort key prefix for AgeGroupIndex query operations"""
        return ''
