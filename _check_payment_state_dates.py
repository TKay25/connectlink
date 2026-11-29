"""Prove the projects dashboard survives hand-entered dates it cannot trust.

Two live projects carry a truncated year in `installment2date` (0006-07-10 and
0026-03-31 - almost certainly a two-digit year that arrived from Excel).  The
installment matrices were built as datetime64[ns], which cannot represent those
years, so `compute_payment_state()` raised "Overflow when converting between
datetime64 units".  `/dashboard` caught the error and rendered the landing page,
so a successful Building Projects login appeared to bounce straight back to
"Choose Your Portal".

This check builds payment frames in memory (no database is opened) and asserts:

  * a year-6 / year-9999 date no longer aborts the dashboard;
  * an unpaid installment due today is "due today", not "overdue" (the same
    line the installments export draws), while `overdue_inst_now` still flags it;
  * unpaid / paid / outstanding money is unchanged.

Run:  python _check_payment_state_dates.py
"""
import datetime as dt
import os
import sys
import types

# Never reach the live database from a developer machine.
os.environ['DATABASE_URL'] = 'postgresql://u:p@127.0.0.1:9/nodb'
os.environ['APP_ENV'] = 'development'
os.environ['FLASK_ENV'] = 'development'
os.environ.pop('ALLOW_PROD_DB_WRITE', None)

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, '_check_payment_state_dates_out.txt')
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append(('PASS  ' if ok else 'FAIL  ') + name + (('  -> ' + str(detail)) if detail else ''))
    print(RESULTS[-1])
    try:
        with open(OUT, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(RESULTS) + '\n')
    except Exception:                                                   # noqa: BLE001
        pass


wp = types.ModuleType('weasyprint')
wp.HTML = object
wp.CSS = object
sys.modules.setdefault('weasyprint', wp)

import numpy as np                                                      # noqa: E402
import pandas as pd                                                     # noqa: E402

import ConnectLink                                                      # noqa: E402

COLS = ConnectLink.PAYMENT_DF_COLUMNS


def make_row(pid, contract, deposit, installments):
    row = {c: None for c in COLS}
    row.update({
        'id': pid, 'clientname': 'Client %s' % pid, 'clientwanumber': '263771000000',
        'projectname': 'Project %s' % pid,
        'totalcontractamount': contract, 'depositorbullet': deposit,
    })
    for i, (amount, due, paid) in enumerate(installments, start=1):
        row['installment%damount' % i] = amount
        row['installment%dduedate' % i] = due
        row['installment%ddate' % i] = paid
    return row


today = dt.date.today()
yesterday = today - dt.timedelta(days=1)
tomorrow = today + dt.timedelta(days=1)

df = pd.DataFrame([
    # 1 - due today and unpaid: the status table counts it as overdue today
    make_row(1, 1000, 100, [(200, today, None)]),
    # 2 - due tomorrow and unpaid: not overdue yet
    make_row(2, 1000, 0, [(200, tomorrow, None)]),
    # 3 - due yesterday, paid
    make_row(3, 1000, 0, [(200, yesterday, yesterday)]),
    # 4/5 - the production poison: years far outside datetime64[ns]
    make_row(4, 1000, 0, [(None, None, None), (1076.67, dt.date(6, 7, 10), dt.date(6, 7, 10))]),
    make_row(5, 1000, 0, [(163, dt.date(26, 3, 31), dt.date(9999, 12, 31))]),
    # 6 - every scheduled installment paid but contract still above deposit+paid
    make_row(6, 1000, 100, [(300, yesterday, yesterday)]),
], columns=COLS)

try:
    state = ConnectLink.compute_payment_state(df)
    crashed = None
except Exception as exc:                                                # noqa: BLE001
    state = None
    crashed = '%s: %s' % (type(exc).__name__, exc)

check('a mistyped year no longer aborts the projects dashboard', crashed is None, crashed)

if state is not None:
    check('installment dates are held at day resolution',
          state['due_naive'].dtype == np.dtype('datetime64[D]')
          and state['paid_naive'].dtype == np.dtype('datetime64[D]'),
          (state['due_naive'].dtype, state['paid_naive'].dtype))
    check('an installment due today is not overdue',
          state['is_overdue'].tolist() == [False, False, False, False, False, False],
          state['is_overdue'].tolist())
    check('the overdue amount stays at zero while nothing is past due',
          np.round(state['overdue_amount'], 2).tolist() == [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
          np.round(state['overdue_amount'], 2).tolist())
    check('the installment due today is reported as due today',
          bool(state['due_today_inst'][0, 0]) and not bool(state['due_today_inst'][1, 0]))
    check('due today still counts for the overdue-now view used by reminders',
          bool(state['overdue_inst_now'][0, 0]) and not bool(state['overdue_inst'][0, 0]))
    check('a mistyped year still reads as a paid installment',
          bool(state['is_paid'][3, 1]) and bool(state['is_paid'][4, 0]))
    check('deposit + paid installments is unchanged',
          np.round(state['total_paid'], 2).tolist() == [100.0, 0.0, 200.0, 1076.67, 163.0, 400.0],
          np.round(state['total_paid'], 2).tolist())
    check('settled projects with money still owed stay Outstanding, not Overdue',
          state['is_outstanding'].tolist() == [False, False, True, False, True, True]
          and np.round(state['outstanding_balance'], 2).tolist() == [0.0, 0.0, 800.0, 0.0, 837.0, 600.0],
          (state['is_outstanding'].tolist(), np.round(state['outstanding_balance'], 2).tolist()))

    # A payment recorded without a due date must still be money received - the
    # cards count it and so does the installments export.
    no_due = ConnectLink.compute_payment_state(pd.DataFrame(
        [make_row(9, 500, 0, [(200, None, yesterday)])], columns=COLS))
    check('a payment with no due date still counts as paid',
          bool(no_due['is_paid'][0, 0]) and np.round(no_due['total_paid'], 2).tolist() == [200.0],
          np.round(no_due['total_paid'], 2).tolist())
    check('a payment with no due date is never overdue',
          no_due['is_overdue'].tolist() == [False] and no_due['due_today_inst'].tolist() == [[False] * 10],
          (no_due['is_overdue'].tolist(), no_due['due_today_inst'].tolist()))

    # --- card totals (the numbers printed in the payment portal) ---------------
    # Every card is measured on the installment's DUE date: an installment due in
    # November but paid in October is a November paid installment.
    month_start = today.replace(day=1)
    prev_month_day = month_start - dt.timedelta(days=1)

    card_df = pd.DataFrame([
        # 1: 200 due today (unpaid)
        make_row(11, 0, 0, [(200, today, None)]),
        # 2: 100 due last month, still unpaid -> overdue
        make_row(12, 0, 0, [(100, prev_month_day, None)]),
        # 3: 500 due today, paid last month -> counts as a paid installment due today
        make_row(13, 0, 0, [(500, today, prev_month_day)]),
        # 4: 700 due last month, paid today -> last month's installment, not today's
        make_row(14, 0, 0, [(700, prev_month_day, today)]),
        # 5: 900 due today, paid with a mis-keyed future date -> still due-today paid
        make_row(15, 0, 0, [(900, today, dt.date(today.year + 3, 6, 1))]),
        # 6: 400 paid but the due date was never filled in -> not in any period
        make_row(16, 0, 0, [(400, None, today)]),
    ], columns=COLS)
    card_state = ConnectLink.compute_payment_state(card_df)
    cards = ConnectLink.compute_payment_stats(card_df, card_state, today)

    check('TODAY "Due" is the installment falling due today, not zero',
          round(cards['today_due'], 2) == 200.0 and cards['today_due_projects'] == 1,
          (cards['today_due'], cards['today_due_projects']))
    check('TODAY "Paid" counts installments DUE today that are paid, whenever the money came',
          round(cards['today_paid'], 2) == 1400.0 and cards['today_paid_projects'] == 2,
          (cards['today_paid'], cards['today_paid_projects']))
    check('an installment due last month but paid today is not in the month figure',
          round(cards['month_paid'], 2) == 1400.0,
          cards['month_paid'])
    check('TOTAL Overdue is past-due only (matches the installments workbook)',
          round(cards['total_overdue'], 2) == 100.0 and cards['total_overdue_projects'] == 1,
          (cards['total_overdue'], cards['total_overdue_projects']))
    # 700 (due last month, paid today) counts for the year when that month is in
    # this year; the 400 with no due date never counts anywhere.
    expected_year = 1400.0 + (700.0 if prev_month_day.year == today.year else 0.0)
    check('a payment with no due date is excluded from every period bucket',
          round(cards['year_paid'], 2) == round(expected_year, 2),
          (cards['year_paid'], expected_year))
    check('TOTAL Due keeps the same money as before (overdue + future + outstanding)',
          round(cards['total_due'], 2) == round(100.0 + 200.0, 2),
          cards['total_due'])

    # The month card must equal the installments export's "Paid Installments"
    # sheet total for the same month - the reconciliation that was being asked for.
    export_paid_rows = []
    for pid, ins in [(21, [(1000, prev_month_day, dt.date(today.year, today.month, 1))]),
                     (22, [(700, today, today)]),
                     (23, [(500, today, None)])]:
        export_paid_rows.append(make_row(pid, 0, 0, ins))
    exp_df = pd.DataFrame(export_paid_rows, columns=COLS)
    exp_state = ConnectLink.compute_payment_state(exp_df)
    exp_stats = ConnectLink.compute_payment_stats(exp_df, exp_state, today)
    due_this_month_paid = sum(
        amount for _pid, ins in [(21, [(1000, prev_month_day, None)]),
                                 (22, [(700, today, today)]),
                                 (23, [(500, today, None)])]
        for amount, due, paid in ins
        if paid and due and due.year == today.year and due.month == today.month
    )
    check('month Paid equals the export "Paid Installments" definition',
          round(exp_stats['month_paid'], 2) == round(due_this_month_paid, 2),
          (exp_stats['month_paid'], due_this_month_paid))

    empty = ConnectLink.compute_payment_state(pd.DataFrame(columns=COLS))
    check('an empty portfolio still returns usable shapes',
          empty['amounts'].shape == (0, 10) and empty['installments_due'].shape == (0,),
          (empty['amounts'].shape, empty['installments_due'].shape))

failures = [r for r in RESULTS if r.startswith('FAIL')]
print('\n%d checks, %d failed' % (len(RESULTS), len(failures)))
sys.exit(1 if failures else 0)
