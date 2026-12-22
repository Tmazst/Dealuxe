"""Age and profile requirements for new real-money wallet activity."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


MINIMUM_REAL_MONEY_AGE = 18
_SAST = timezone(timedelta(hours=2))


def local_date():
    return datetime.now(_SAST).date()


@dataclass(frozen=True)
class CashEligibilityIssue:
    code: str
    message: str
    profile_field: str = ''

    def as_dict(self):
        return {
            'code': self.code,
            'message': self.message,
            'profile_field': self.profile_field,
        }


def cash_eligibility_issue(user, *, today=None):
    """Check the saved profile. Identity-document verification is a separate step."""
    # Passwordless accounts originate on an external platform. They remain
    # free-play-only even if profile fields are later completed; enabling cash
    # requires a separately reviewed account-upgrade flow.
    if not getattr(user, 'password_hash', None):
        return CashEligibilityIssue(
            'external_platform_restricted',
            'Real-money features are unavailable for this platform account.',
        )
    today = local_date() if today is None else today
    born = user.date_of_birth
    if born and born <= today:
        age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        if age < MINIMUM_REAL_MONEY_AGE:
            return CashEligibilityIssue(
                'underage', 'You must be 18 or older to play with real cash payments.',
            )
    if not (user.id_number or '').strip():
        return CashEligibilityIssue(
            'identity_required',
            'Update your ID or passport number and date of birth in your profile to use real cash payments.',
            'id_number',
        )
    if not born or born > today:
        return CashEligibilityIssue(
            'identity_required',
            'Update your date of birth in your profile to use real cash payments.',
            'date_of_birth',
        )
    return None
