"""Versioned tournament payout schedules and exact-cent prize calculation."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


ENTRY_FEES = (2, 5, 10)
LEGACY_PLACE_PCTS = (Decimal('50'), Decimal('12.5'), Decimal('6'))
CENT = Decimal('0.01')


def duel_prize_schedule(base_schedule):
    """Use the configured cash platform share; award the remainder to first place."""
    platform = Decimal(str(base_schedule['platform']))
    return {'placements': [str(Decimal('100') - platform)], 'platform': str(platform)}


def build_prize_schedules(environ):
    schedules = {}
    for key, fees, default_places, default_platform in (
        ('E2', (2,), '62.5,25', '12.5'),
        ('E5_E10', (5, 10), '50,26,6,3', '15'),
    ):
        prefix = f'TOURNAMENT_{key}'
        try:
            places = tuple(Decimal(value.strip()) for value in environ.get(
                f'{prefix}_PLACE_PCTS', default_places,
            ).split(','))
            platform = Decimal(environ.get(f'{prefix}_PLATFORM_PCT', default_platform).strip())
            values = (*places, platform)
            if (
                not 1 <= len(places) <= 4
                or any(not v.is_finite() or not 0 <= v <= 100 for v in values)
                or any(v == 0 for v in places)
                or len(places) != len(default_places.split(','))
                or sum(values) != 100
            ):
                raise ValueError
        except (InvalidOperation, ValueError):
            raise RuntimeError(f'{prefix} prize percentages must match its placements and total 100%') from None
        for fee in fees:
            schedules[fee] = {'placements': [str(p) for p in places], 'platform': str(platform)}
    return schedules


def calculate_prizes(gross, schedule):
    """Return placement amounts plus the platform share, conserving every cent."""
    gross = Decimal(str(gross)).quantize(CENT, rounding=ROUND_HALF_UP)
    if schedule is None:
        return [(gross * p / 100).quantize(CENT, rounding=ROUND_HALF_UP)
                for p in LEGACY_PLACE_PCTS], None
    percentages = [Decimal(p) for p in (*schedule['placements'], schedule['platform'])]
    total_cents = int(gross / CENT)
    shares = [total_cents * percentage / 100 for percentage in percentages]
    cents = [int(share) for share in shares]
    # Allocate residual cents to the largest remainders. Ties follow placement order.
    order = sorted(range(len(shares)), key=lambda index: (cents[index] - shares[index], index))
    for index in order[:total_cents - sum(cents)]:
        cents[index] += 1
    amounts = [cent * CENT for cent in cents]
    return amounts[:-1], amounts[-1]


def prize_preview(tournament):
    estimated = tournament.status == 'open'
    if tournament.status == 'cancelled':
        return {'estimated': False, 'total': 0.0, 'placements': []}
    gross = (Decimal(str(tournament.entry_fee)) * tournament.max_players
             if estimated else tournament.prize_pool_amount)
    if estimated and tournament.prize_schedule:
        gross += Decimal(tournament.prize_schedule.get('contribution', 0)) / 100
    if not estimated and tournament.id:
        from database import TournamentPrizePool

        rows = TournamentPrizePool.query.filter_by(tournament_id=tournament.id).order_by(TournamentPrizePool.placement).all()
        if rows:
            return {
                'estimated': False,
                'total': round(sum(row.prize_amount for row in rows), 2),
                'placements': [{'placement': row.placement, 'amount': row.prize_amount} for row in rows],
            }
    amounts, _platform = calculate_prizes(gross, tournament.prize_schedule)
    return {
        'estimated': estimated,
        'total': float(sum(amounts)),
        'placements': [{'placement': index, 'amount': float(amount)}
                       for index, amount in enumerate(amounts, 1)],
    }
