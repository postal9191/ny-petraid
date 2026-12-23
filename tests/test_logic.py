# -*- coding: utf-8 -*-
"""Offline behaviour tests for mod_nyPetRaid (python 2.7)."""
import json
import os
import shutil
import sys
import tempfile
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MOD_DIR = os.path.join(ROOT, 'res', 'scripts', 'client', 'gui', 'mods')

sys.path.insert(0, HERE)
sys.path.insert(0, MOD_DIR)

import fake_client  # noqa: E402

FAILURES = []


def check(condition, message):
    if not condition:
        FAILURES.append(message)
        print('FAIL: %s' % message)
    else:
        print('ok: %s' % message)


def setup():
    tmp = tempfile.mkdtemp(prefix='nypet-')
    os.chdir(tmp)
    env = fake_client.install()
    env.state.reset()
    import mod_nyPetRaid as mod
    mod._g_autoRaid = mod._AutoRaid()
    mod._g_autoRaid.start()
    env.state.reset()
    return env


def fresh(mod, **cfg):
    auto = mod._AutoRaid()
    auto._cfg = dict(mod._DEFAULTS)
    # these cases exercise the automatic receipt picker; the shipped default is
    # "repeat", which is covered by test_clean_install_* below
    auto._cfg['recipePolicy'] = 'preset'
    auto._cfg.update(cfg)
    auto._log = mod._Log(auto._cfg)
    return auto


def readyProvider(mod, indicators, threshold=300, maxPoints=6000, scale=100):
    modState = fake_client.STATE
    fake_client.makeConfig  # silence linters
    modState.config = fake_client.makeConfig(
        threshold,
        {'satiety': fake_client._fakeIndicator('satiety', maxPoints, scale),
         'comfort': fake_client._fakeIndicator('comfort', maxPoints, scale)})
    modState.playerInfo = fake_client.makePlayerInfo(indicators)
    return modState


def test_receive():
    env = setup()
    import mod_nyPetRaid as mod
    st = env.state
    st.raidState = env.RaidState.FINISHED
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['receive'], 'finished raid -> receive reward (%r)' % (st.names(),))
    auto._step()
    check(st.names() == ['receive'], 'second tick waits for the pending command')
    st.resolve('receive')(0, '', {})
    check(auto._pending is None, 'callback clears pending')
    check(auto._waitUntil > 0, 'callback sets cooldown')


def test_speedup():
    env = setup()
    import mod_nyPetRaid as mod
    st = env.state
    st.raidState = env.RaidState.ACTIVE
    st.boostAmount = 3
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['speedup'], 'active raid with boosts -> speedup (%r)' % (st.names(),))

    st.calls = []
    st.boostAmount = 0
    auto = fresh(mod)
    auto._step()
    check(st.names() == [], 'no boosts -> no speedup')


def test_feed():
    env = setup()
    import mod_nyPetRaid as mod
    st = readyProvider(mod, {'satiety': 100, 'comfort': 400})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 5, 'comfort': 0}
    auto = fresh(mod, feedReserve=1)
    auto._step()
    check(st.names() == ['activateItem'], 'hungry pet -> activateItem (%r)' % (st.names(),))
    check(st.last('activateItem')[1:] == (101, 2),
          'feed amount = ceil((300-100)/100) = 2, item 101 (%r)' % (st.last('activateItem'),))
    st.calls = []
    auto._step()
    check(st.names() == [], 'feed cooldown blocks a second request')


def test_feed_capped_by_stock():
    env = setup()
    import mod_nyPetRaid as mod
    st = readyProvider(mod, {'satiety': 0, 'comfort': 400})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 1, 'comfort': 0}
    auto = fresh(mod, feedReserve=1)
    auto._step()
    check(st.last('buyItems')[1] == {101: 2},
          'one item in stock -> the missing two are bought (%r)' % (st.last('buyItems'),))


def test_locked_indicator_ignored():
    env = setup()
    import mod_nyPetRaid as mod
    st = readyProvider(mod, {'satiety': 400, 'comfort': 400, 'activity': 0})
    st.config.indicators['activity'] = fake_client._fakeIndicator('activity')
    st.locked = set(['activity'])
    st.raidState = env.RaidState.NOT_ACTIVE
    st.components = {1: {'credits': 100}}
    st.meta = {'disclosedReceipts': {'public': {
        '9': {'slots': [1, 1, 1], 'rewards': [{'duration': 3600}], 'weight': 1.0}}},
        'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10000})
    auto = fresh(mod, feedReserve=1)
    auto._step()
    check(st.names() == ['start'], 'locked activity does not block the raid (%r)' % (st.names(),))


def _receiptSetup(env):
    st = env.state
    readyProvider(import_mod(), {'satiety': 6000, 'comfort': 6000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.components = {
        1: {'credits': 50000}, 2: {'credits': 50000}, 3: {'credits': 50000},
        4: {'gold': 250}, 5: {'credits': 1000}, 6: {'credits': 1000},
    }
    st.meta = {'disclosedReceipts': {'public': {
        '10': {'slots': [1, 2, 3], 'rewards': [{'duration': 8000}], 'weight': 1.0},
        '11': {'slots': [4, 5, 6], 'rewards': [{'duration': 12000}], 'weight': 2.0},
    }}, 'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7, 'gold': 10 ** 5})
    return st


def import_mod():
    import mod_nyPetRaid
    return mod_nyPetRaid


def test_gold_never_spent():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    auto = fresh(mod, allowGold=0)
    auto._step()
    check(st.last('start')[1] == [1, 2, 3],
          'gold receipt skipped, credit receipt chosen (%r)' % (st.last('start'),))


def test_gold_allowed_by_limit():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000, recipePolicy='longest')
    auto._step()
    check(st.last('start')[1] == [4, 5, 6], 'gold allowed under maxGoldPerRaid -> longest receipt')

    st.calls = []
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=100, recipePolicy='longest')
    auto._step()
    check(st.names() == ['start'] and st.last('start')[1] == [1, 2, 3],
          'gold above maxGoldPerRaid -> falls back to credit receipt')

    st.calls = []
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=0, recipePolicy='longest')
    auto._step()
    check(st.last('start')[1] == [4, 5, 6], 'maxGoldPerRaid=0 means no gold limit')


def test_limit_reached_skipped():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.meta['receiptLimits'] = {'11': 5}
    st.meta['disclosedReceipts']['public']['11']['limit'] = 5
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000)
    auto._step()
    check(st.last('start')[1] == [1, 2, 3], 'receipt with limit reached is skipped')


def test_not_enough_resources():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    env.inventory['credits'] = 10
    env.inventory['gold'] = 0
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000)
    auto._step()
    check(st.names() == [], 'no affordable receipt -> nothing sent (%r)' % (st.names(),))


def test_fixed_non_preset_needs_mixing_enabled():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    auto = fresh(mod, recipePolicy='fixed', fixedSlots=[2, 3, 4], allowGold=1,
                 maxGoldPerRaid=1000, allowMixedRecipes=False)
    auto._step()
    check(st.names() == [], 'allowMixedRecipes=0 refuses a hand-made mix (%r)' % (st.names(),))

    auto = fresh(mod, recipePolicy='fixed', fixedSlots=[2, 3, 4], allowGold=1,
                 maxGoldPerRaid=1000)
    auto._step()
    check(st.last('start')[1] == [2, 3, 4],
          'mixing is allowed by default (%r)' % (st.names(),))


def test_mixed_fallback_when_no_preset():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.meta = {'disclosedReceipts': {'public': {
        '10': {'slots': [91, 92, 93], 'rewards': [{'duration': 8000}], 'weight': 1.0}}},
        'receiptLimits': {}, 'raidStatistics': {}}
    auto = fresh(mod)
    auto._step()
    call = st.last('start')
    check(call is not None, 'no preset fits -> mod mixes its own slots (%r)' % (st.names(),))
    check(sorted(call[1]) == [1, 2, 3], 'mixed slots are the cheapest affordable three (%r)'
          % (call[1],))
    check('mixed' in open(os.path.join(os.getcwd(), 'mods', 'ny.petraid',
                                       'raccoon.log')).read(),
          'log marks the raid as mixed')

    st.calls = []
    auto = fresh(mod, allowMixedRecipes=False)
    auto._step()
    check(st.names() == [], 'allowMixedRecipes=0 never mixes (%r)' % (st.names(),))


def test_fixed_policy():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    auto = fresh(mod, recipePolicy='fixed', fixedSlots=[4, 5, 6], allowGold=1, maxGoldPerRaid=1000)
    auto._step()
    check(st.last('start')[1] == [4, 5, 6], 'fixed policy uses fixedSlots')

    st.calls = []
    auto = fresh(mod, recipePolicy='fixed', fixedSlots=[4, 5, 6], allowGold=0)
    auto._step()
    check(st.names() == [], 'fixed policy still respects allowGold=0')


def test_hidden_disabled_skipped():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.meta['disclosedReceipts']['public']['10']['hidden'] = True
    st.meta['disclosedReceipts']['public']['11']['disabled'] = True
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000, allowMixedRecipes=False)
    auto._step()
    check(st.names() == [], 'hidden/disabled receipts are never picked as presets')


def test_stale_raid_data_blocks_start():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.raidData = {'startTime': 1800000000, 'duration': 36000}
    auto = fresh(mod)
    auto._step()
    check(st.names() == [], 'raid data with a live raid blocks a new start')

    st.calls = []
    st.raidData = {'startTime': 1000, 'duration': 60}
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['start'], 'expired raid data does not block')


def test_speedup_burst():
    env = setup()
    mod = import_mod()
    st = env.state
    st.raidState = env.RaidState.ACTIVE
    st.boostAmount = 3
    auto = fresh(mod, speedupBurst=3)
    auto._step()
    check(st.names() == ['speedup'], 'burst: first speedup sent')
    check(auto._burstLeft == 3, 'burst counter starts at 3')
    st.resolve('speedup')(0, '', {})
    check(auto._burstLeft == 2, 'burst counter decremented')
    scheduled = [c for c in st.calls if c[0] == 'callback' and c[1] == 2.0]
    check(len(scheduled) == 1, 'immediate re-check scheduled after a speedup')
    auto._waitUntil = 0
    auto._step()
    check(st.names().count('speedup') == 2, 'second speedup fired without waiting a tick')

    st.calls = []
    auto = fresh(mod, speedupBurst=3)
    auto._step()
    st.resolve('speedup')(0, 'No boosts', {})
    check(auto._burstLeft == 0, 'server refusal stops the burst')


def test_feed_target_state():
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(300, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                            levels=[0, 1000, 2000, 3000, 4000]),
        'comfort': fake_client._fakeIndicator('comfort', 6000, 100,
                                             levels=[0, 1000, 2000, 3000, 4000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 2500, 'comfort': 5000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 20, 'comfort': 20}
    auto = fresh(mod, feedTargetState=3, feedReserve=1)
    auto._step()
    check(st.last('activateItem')[1:] == (101, 5),
          'target state 3 = 3000 points, 2500 -> ceil(500/100)=5 items (%r)'
          % (st.last('activateItem'),))

    st.calls = []
    auto = fresh(mod, feedTargetState=1, feedReserve=1)
    auto._step()
    check(st.names() == [], 'level 1 target is already met -> no feeding')


def test_buy_missing_feed():
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(300, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000]),
        'comfort': fake_client._fakeIndicator('comfort', 6000, 100,
                                              levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 2900, 'comfort': 4000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 0, 'comfort': 0}
    auto = fresh(mod, feedReserve=1)
    auto._step()
    check(st.names() == ['buyItems'], 'empty stock -> buy_items (%r)' % (st.names(),))
    check(st.last('buyItems')[1] == {101: 1}, 'buys exactly the shortfall (%r)'
          % (st.last('buyItems'),))

    st.calls = []
    auto = fresh(mod, maxGoldPerFeed=1, feedReserve=1)
    st.config.indicators['satiety'].item.price = 10
    auto._step()
    check(st.names() == [], 'maxGoldPerFeed caps the purchase')

    st.calls = []
    auto = fresh(mod, buyMissingFeed=False, feedReserve=1)
    auto._step()
    check(st.names() == [], 'buyMissingFeed=false disables buying')


def test_fragments_first():
    env = setup()
    mod = import_mod()
    st = readyProvider(mod, {'satiety': 6000, 'comfort': 6000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.components = {
        10: {'tokens': {'nyLootboxFragment': {'count': 3}}},
        11: {'credits': 1000},
        12: {'gold': 100},
    }
    st.meta = {'disclosedReceipts': {'public': {
        '10': {'slots': [10, 10, 10], 'rewards': [{'duration': 3600}], 'weight': 1.0},
        '11': {'slots': [11, 11, 11], 'rewards': [{'duration': 7200}], 'weight': 1.0},
        '12': {'slots': [12, 12, 12], 'rewards': [{'duration': 12000}], 'weight': 1.0},
    }}, 'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7, 'gold': 10 ** 6, 'tokens': 100})
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=0)
    auto._step()
    check(st.last('start')[1] == [10, 10, 10],
          'fragment receipt wins over longer credit/gold ones (%r)' % (st.last('start'),))

    st.calls = []
    st.meta['receiptLimits'] = {'10': 5}
    st.meta['disclosedReceipts']['public']['10']['limit'] = 5
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=0)
    auto._step()
    check(st.last('start')[1] == [11, 11, 11], 'next tier is the plain-resource receipt')

    st.calls = []
    st.meta['disclosedReceipts']['public']['11']['hidden'] = True
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=0)
    auto._step()
    check(st.last('start')[1] == [12, 12, 12], 'gold receipt is the last resort')


def test_fragment_tokens_override():
    env = setup()
    mod = import_mod()
    st = readyProvider(mod, {'satiety': 6000, 'comfort': 6000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.components = {
        20: {'tokens': {'nyCustomCurrency': {'count': 1}}},
        21: {'credits': 1000},
    }
    st.meta = {'disclosedReceipts': {'public': {
        '20': {'slots': [20, 20, 20], 'rewards': [{'duration': 1000}], 'weight': 1.0},
        '21': {'slots': [21, 21, 21], 'rewards': [{'duration': 9000}], 'weight': 1.0},
    }}, 'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7, 'tokens': 100})

    auto = fresh(mod)
    auto._step()
    check(st.last('start')[1] == [21, 21, 21],
          'unknown token is not treated as a fragment by default')

    st.calls = []
    auto = fresh(mod, fragmentTokens=['nyCustomCurrency'])
    auto._step()
    check(st.last('start')[1] == [20, 20, 20],
          'fragmentTokens forces the fragment tier')


def test_level_target_without_overfeed():
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(4000, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000]),
        'comfort': fake_client._fakeIndicator('comfort', 6000, 100,
                                              levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 2500, 'comfort': 5000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 50, 'comfort': 50}

    auto = fresh(mod, feedTargetState=3, feedToRaidPoint=False, feedReserve=1)
    auto._step()
    check(st.last('activateItem')[1:] == (101, 5),
          'level 3 is the target, raid point above it is ignored (%r)'
          % (st.last('activateItem'),))

    st.calls = []
    auto = fresh(mod, feedTargetState=3, feedToRaidPoint=True, feedReserve=1)
    auto._step()
    check(st.last('activateItem')[1:] == (101, 15),
          'feedToRaidPoint=true feeds up to the raid point instead (%r)'
          % (st.last('activateItem'),))


def test_activity_is_fed_too():
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(300, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000]),
        'comfort': fake_client._fakeIndicator('comfort', 6000, 100,
                                              levels=[0, 1000, 2000, 3000]),
        'activity': fake_client._fakeIndicator('activity', 6000, 100,
                                               levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 4000, 'comfort': 4000,
                                                'activity': 2500})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 10, 'comfort': 10, 'activity': 10}
    auto = fresh(mod, feedTargetState=3, feedReserve=1)
    auto._step()
    check(st.last('activateItem')[1:] == (103, 5),
          'activity is maintained at level 3 as well (%r)' % (st.last('activateItem'),))


def test_readiness_guard():
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(4000, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000]),
        'comfort': fake_client._fakeIndicator('comfort', 6000, 100,
                                              levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 3000, 'comfort': 3000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 50, 'comfort': 50}
    st.components = {1: {'credits': 100}}
    st.meta = {'disclosedReceipts': {'public': {
        '9': {'slots': [1, 1, 1], 'rewards': [{'duration': 3600}], 'weight': 1.0}}},
        'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7})

    auto = fresh(mod, feedToRaidPoint=False, feedReserve=1)
    auto._step()
    check(st.names() == [], 'below the raid point nothing is sent (%r)' % (st.names(),))

    auto = fresh(mod, feedToRaidPoint='auto', feedReserve=1)
    auto._step()
    tops = [c for c in st.calls if c[0] == 'activateItem']
    check(sorted(c[1:] for c in tops) == [(101, 10), (102, 10)],
          'auto mode tops both indicators up to the raid point in one tick (%r)'
          % (st.calls,))

    st.calls = []
    st.meta = {'disclosedReceipts': {'public': {
        '9': {'slots': [1, 1, 1], 'rewards': [{'duration': 3600}], 'weight': 1.0}}},
        'receiptLimits': {}, 'raidStatistics': {}}
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 4000, 'comfort': 4000})
    auto = fresh(mod, feedToRaidPoint=False, feedReserve=1)
    auto._step()
    check(st.names() == ['start'], 'raid starts once the raid point is met')


def test_tick_survives_bad_config():
    env = setup()
    mod = import_mod()
    st = env.state
    auto = fresh(mod, tick=None)
    auto._tick()
    delays = [call[1] for call in st.calls if call[0] == 'callback']
    check(60 in delays, 'tick=null falls back to 60 s instead of killing the loop (%r)'
          % (st.calls,))


def test_backoff_matches_server_text():
    env = setup()
    mod = import_mod()
    st = env.state
    st.raidState = env.RaidState.FINISHED
    auto = fresh(mod)
    auto._step()
    st.resolve('receive')(0, 'Not finished', {})
    check(auto._waitUntil - 0 >= 100, 'Not finished -> long backoff')
    st.calls = []
    st.raidState = env.RaidState.ACTIVE
    st.boostAmount = 1
    auto = fresh(mod)
    auto._step()
    st.resolve('speedup')(0, 'Speedup failed: Service validation error', {})
    check(auto._waitUntil > 0 and auto._burstLeft == 0,
          'Service validation error stops the burst with a backoff')


def test_buy_partial_deficit():
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(300, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000]),
        'comfort': fake_client._fakeIndicator('comfort', 6000, 100,
                                              levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 2500, 'comfort': 4000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 2, 'comfort': 10}
    auto = fresh(mod, feedReserve=1)
    auto._step()
    check(st.names() == ['buyItems'], 'partial stock buys the deficit first (%r)'
          % (st.names(),))
    check(st.last('buyItems')[1] == {101: 3}, 'buys need - owned items (%r)'
          % (st.last('buyItems'),))


def test_start_payload_is_plain_str():
    env = setup()
    mod = import_mod()
    st = readyProvider(mod, {u'satiety': 6000, u'comfort': 6000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.components = {1: {'credits': 100}}
    st.meta = {'disclosedReceipts': {'public': {
        '9': {'slots': [1, 1, 1], 'rewards': [{'duration': 3600}], 'weight': 1.0}}},
        'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7})
    auto = fresh(mod)
    auto._step()
    call = st.last('start')
    check(call[1] == [1, 1, 1], 'slots are a list of ints (%r)' % (call[1],))
    check(all(isinstance(x, int) and not isinstance(x, long) for x in call[1]),
          'slots hold plain ints, not long (%r)' % ([type(x) for x in call[1]],))
    check(type(call[2]) is str,
          'log string is plain str, otherwise Account.perform rejects it (%r)'
          % (type(call[2]),))


def test_pet_log_handles_unicode_names():
    env = setup()
    mod = import_mod()
    st = readyProvider(mod, {u'satiety': 10, u'comfort': 20})
    auto = fresh(mod)
    text = auto._petLog(fake_client.makeProvider())
    check(type(text) is str, 'pet log string is str even with unicode indicator names')
    check('satiety' in text, 'pet log keeps indicator names (%r)' % (text,))


def test_raid_dump_written():
    env = setup()
    mod = import_mod()
    st = readyProvider(mod, {'satiety': 6000, 'comfort': 6000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.components = {1: {'credits': 100}}
    st.meta = {'disclosedReceipts': {'public': {
        '9': {'slots': [1, 1, 1], 'rewards': [{'duration': 3600, 'tokens': {}}],
              'hidden': True}}}, 'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7})
    auto = fresh(mod)
    auto._step()
    path = os.path.join(os.getcwd(), 'mods', 'ny.petraid', 'raccoon-dump.json')
    check(os.path.isfile(path), 'raid dump written to %s' % path)
    data = json.load(open(path))
    receipts = data['raid_meta']['disclosedReceipts']['public']
    check('9' in receipts, 'dump keeps hidden receipts the UI hides (%r)' % (receipts.keys(),))
    check(data['server_settings']['raid_config']['components'].get('1') == {'credits': 100},
          'dump keeps component costs (%r)'
          % (data['server_settings']['raid_config']['components'],))
    check(data['pet_config']['raidScalePoint'] == 300, 'dump keeps the pet config')


def test_priority_receipts():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000)
    auto._step()
    check(st.last('start')[1] == [1, 2, 3], 'without priority the cheapest tier wins (%r)'
          % (st.last('start'),))

    st.calls = []
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000, priorityReceipts=[11])
    auto._step()
    check(st.last('start')[1] == [4, 5, 6],
          'priorityReceipts overrides the tier order (%r)' % (st.last('start'),))
    check('priority receipt 11 chosen' in open(os.path.join(os.getcwd(), 'mods', 'ny.petraid',
                                                             'raccoon.log')).read(),
          'priority pick is logged')

    st.calls = []
    st.meta['disclosedReceipts']['public']['11']['limit'] = 1
    st.meta['receiptLimits'] = {'11': 1}
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000, priorityReceipts=[11])
    auto._step()
    check(st.last('start')[1] == [1, 2, 3],
          'a priority receipt at its limit is skipped, fallback picks another (%r)'
          % (st.last('start'),))

    st.calls = []
    st.meta['receiptLimits'] = {}
    env.inventory['gold'] = 0
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000, priorityReceipts=[11])
    auto._step()
    check(st.last('start')[1] == [1, 2, 3],
          'an unaffordable priority receipt is skipped, nothing else breaks (%r)'
          % (st.last('start'),))


def test_reward_log_written():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.raidState = env.RaidState.FINISHED
    auto = fresh(mod, allowGold=1, maxGoldPerRaid=1000)
    auto._step()
    st.resolve('receive')(0, '', {'bonus': [{'tokens': {'lootBox:400091': {'count': 1}}}]})
    path = os.path.join(os.getcwd(), 'mods', 'ny.petraid', 'raccoon-rewards.jsonl')
    check(os.path.isfile(path), 'reward log created at %s' % path)
    line = json.loads(open(path).read().strip().splitlines()[-1])
    check(line['bonus'][0]['tokens']['lootBox:400091']['count'] == 1,
          'reward payload is kept (%r)' % (line,))


def test_config_file_written():
    env = setup()
    import mod_nyPetRaid as mod
    fresh(mod)
    path = os.path.join(os.getcwd(), 'mods', 'configs', 'ny.petraid', 'config.json')
    check(os.path.isfile(path), 'default config file created at %s' % path)
    data = json.load(open(path))
    check(data.get('allowGold') == 0, 'defaults keep gold off until configured')
    check(data.get('maxGoldPerRaid') == 0, 'default config has no gold cap per raid')
    check(data.get('recipePolicy') == 'repeat', 'default repeats the player own raid')
    check(data.get('configVersion') == 2, 'default config carries the schema version')
    check(data.get('allowMixedRecipes') is True, 'default allows mixing when no preset fits')
    check(data.get('feedTargetState') == 3, 'default feed target is state 3')
    check(data.get('feedToRaidPoint') == 'auto', 'feed target tops up to the raid point only if needed')
    check(data.get('buyMissingFeed') is True, 'default config buys missing feed items')


def test_clean_install_repeats_last_raid_from_statistics():
    """A fresh install with no replay.json must resend the raid the game recorded."""
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.meta['raidStatistics'] = {
        '0': {'components': [2, 3, 5], 'startTime': 1796196000}}
    auto = mod._g_autoRaid
    auto._step()
    check(st.names() == ['start'], 'clean config -> repeat starts (%r)' % (st.names(),))
    check(st.last('start')[1] == [2, 3, 5],
          'statistics components are resent (%r)' % (st.last('start')[1],))


def test_clean_install_repeats_handmade_raid_without_receipt():
    """raidStatistics of a hand-made raid carries only components, no receiptID."""
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.meta['raidStatistics'] = {
        '0': {'components': [2, 5, 6], 'startTime': 1796196000,
              'bonus': {'credits': 15000}}}
    auto = mod._g_autoRaid
    auto._step()
    check(st.names() == ['start'],
          'hand-made raid is repeated too (%r)' % (st.names(),))
    check(st.last('start')[1] == [2, 5, 6],
          'its own components are reused (%r)' % (st.last('start')[1],))


def test_clean_install_captures_and_repeats_running_raid():
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'componentIDs': [2, 3, 5], 'startTime': 1796196000,
                   'duration': 3600}
    auto = mod._g_autoRaid
    auto._step()
    check(os.path.isfile(auto._replayPath()), 'running raid captured to replay.json')
    st.raidState = env.RaidState.NOT_ACTIVE
    st.raidData = {}
    st.calls = []
    auto._step()
    check(st.names() == ['start'], 'after it ends the same raid is sent (%r)'
          % (st.names(),))
    check(st.last('start')[1] == [2, 3, 5],
          'captured slots are repeated (%r)' % (st.last('start')[1],))


def test_migration_upgrades_untouched_preset_config():
    env = setup()
    import mod_nyPetRaid as mod
    auto = mod._AutoRaid()
    path = auto._configPath()
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    old = dict(mod._DEFAULTS)
    old.pop('configVersion', None)
    old['recipePolicy'] = 'preset'
    fh = open(path, 'wb')
    try:
        fh.write(json.dumps(old))
    finally:
        fh.close()
    cfg = auto._loadConfig()
    check(cfg.get('recipePolicy') == 'repeat',
          'old untouched preset becomes repeat (%r)' % (cfg.get('recipePolicy'),))
    saved = json.load(open(path))
    check(saved.get('recipePolicy') == 'repeat', 'migration is saved to disk')
    check(saved.get('configVersion') == 2, 'schema version is stored (%r)'
          % (saved.get('configVersion'),))


def test_migration_keeps_explicit_preset_configurations():
    env = setup()
    import mod_nyPetRaid as mod
    auto = mod._AutoRaid()
    path = auto._configPath()
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    old = dict(mod._DEFAULTS)
    old.pop('configVersion', None)
    old['recipePolicy'] = 'preset'
    old['priorityReceipts'] = [22]
    fh = open(path, 'wb')
    try:
        fh.write(json.dumps(old))
    finally:
        fh.close()
    cfg = auto._loadConfig()
    check(cfg.get('recipePolicy') == 'preset',
          'explicit preset with priorities is kept (%r)' % (cfg.get('recipePolicy'),))
    saved = json.load(open(path))
    check(saved.get('configVersion') == 2, 'schema version is stamped anyway')
    saved['configVersion'] = 2
    saved['recipePolicy'] = 'preset'
    saved['priorityReceipts'] = []
    fh = open(path, 'wb')
    try:
        fh.write(json.dumps(saved))
    finally:
        fh.close()
    cfg2 = auto._loadConfig()
    check(cfg2.get('recipePolicy') == 'preset',
          'preset on the current schema is never rewritten (%r)'
          % (cfg2.get('recipePolicy'),))


def test_panel_auto_choice_forces_repeat():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    cfg = dict(auto._cfg)
    cfg['configVersion'] = 2
    cfg['recipePolicy'] = 'preset'
    cfg['replaySlots'] = [1, 2, 3]
    panel = mod._Panel(auto)
    panel._writeConfig(cfg)
    panel._options = [[], [1, 2, 3]]
    panel._baseline = {'enabled': True, 'feedPet': True, 'takeReward': True,
                       'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
                       'raidChoice': 1}
    panel._applied = {}
    panel._onChanged('ny.petraid', dict(panel._baseline, raidChoice=0))
    data = json.load(open(auto._configPath()))
    check(data.get('recipePolicy') == 'repeat',
          'picking "Авто" turns repeat mode on (%r)' % (data.get('recipePolicy'),))
    check(data.get('replaySlots') == [],
          'picking "Авто" clears the pinned slots (%r)' % (data.get('replaySlots'),))


def test_panel_unrelated_toggle_keeps_pinned_plan():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    cfg = dict(auto._cfg)
    cfg['configVersion'] = 2
    cfg['recipePolicy'] = 'repeat'
    cfg['replaySlots'] = [4, 5, 6]
    panel = mod._Panel(auto)
    panel._writeConfig(cfg)
    panel._options = [[], [1, 2, 3]]
    panel._baseline = {'enabled': True, 'feedPet': True, 'takeReward': True,
                       'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
                       'raidChoice': 0}
    panel._applied = {}
    panel._onChanged('ny.petraid', dict(panel._baseline, sendRaid=False))
    data = json.load(open(auto._configPath()))
    check(data.get('replaySlots') == [4, 5, 6],
          'unchanged radio does not wipe the plan (%r)' % (data.get('replaySlots'),))
    check(data.get('sendRaid') is False, 'the toggled checkbox is applied')
    check(data.get('recipePolicy') == 'repeat', 'policy stays repeat')


def test_repeat_captures_running_raid():
    env = setup()
    import mod_nyPetRaid as mod
    st = env.state
    st.raidState = env.RaidState.ACTIVE
    st.boostAmount = 0
    st.raidData = {'componentIDs': [4, 8, 13], 'startTime': 1796214495,
                   'duration': 32400}
    auto = fresh(mod, recipePolicy='repeat')
    auto._step()
    path = auto._replayPath()
    check(os.path.isfile(path), 'running raid -> replay.json written')
    data = json.load(open(path))
    check(data.get('slots') == [4, 8, 13],
          'replay.json keeps the running slots (%r)' % (data.get('slots'),))
    check(auto._replay.get('slots') == [4, 8, 13], 'replay slots cached in memory')


def test_repeat_starts_the_same_slots():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat')
    auto._saveReplay([1, 2, 3], 10)
    auto._step()
    check(st.names() == ['start'], 'repeat -> start (%r)' % (st.names(),))
    check(st.last('start')[1] == [1, 2, 3],
          'same slots as the saved raid (%r)' % (st.last('start')[1],))


def test_repeat_without_known_slots_waits():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat')
    auto._step()
    check(st.names() == [], 'no known slots -> nothing started (%r)' % (st.names(),))


def test_repeat_unaffordable_waits():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    env.inventory['credits'] = 0
    auto = fresh(mod, recipePolicy='repeat')
    auto._saveReplay([1, 2, 3], 10)
    auto._step()
    check(st.names() == [], 'unaffordable repeat -> nothing started (%r)' % (st.names(),))


def test_repeat_respects_receipt_limit():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    st.meta['disclosedReceipts']['public']['10']['limit'] = 5
    st.meta['receiptLimits'] = {'10': 5}
    auto = fresh(mod, recipePolicy='repeat')
    auto._saveReplay([1, 2, 3], 10)
    auto._step()
    check(st.names() == [], 'exhausted repeat receipt -> nothing started (%r)' % (st.names(),))


def test_repeat_config_override():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', replaySlots=[4, 5, 6],
                 allowGold=1, maxGoldPerRaid=1000)
    auto._step()
    check(st.names() == ['start'], 'replaySlots override -> start (%r)' % (st.names(),))
    check(st.last('start')[1] == [4, 5, 6],
          'replaySlots win over stats (%r)' % (st.last('start')[1],))


def test_repeat_falls_back_to_receipt_statistics():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    st.meta['raidStatistics'] = {'0': {'receiptID': 10, 'startTime': 1796196000}}
    auto = fresh(mod, recipePolicy='repeat')
    auto._step()
    check(st.names() == ['start'], 'statistics fallback -> start (%r)' % (st.names(),))
    check(st.last('start')[1] == [1, 2, 3],
          'statistics fallback repeats the preset slots (%r)' % (st.last('start')[1],))


def test_version_dir_prefers_folder_with_mods():
    env = setup()
    import mod_nyPetRaid as mod
    root = tempfile.mkdtemp(prefix='nyroot-')
    try:
        for name, count in (('1.47.0.0', 3), ('1.47.0.1', 1), ('1.48.0.0', 1)):
            folder = os.path.join(root, 'mods', name)
            os.makedirs(folder)
            for index in range(count):
                open(os.path.join(folder, 'm%d.mtmod' % index), 'w').close()
        picked = mod._version_dir(root)
        check(picked.endswith('1.47.0.0'),
              'version dir with more installed mods wins (%s)' % (picked,))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_version_dir_follows_paths_xml():
    env = setup()
    import mod_nyPetRaid as mod
    root = tempfile.mkdtemp(prefix='nyroot-')
    try:
        for name in ('1.47.0.0', '1.48.0.0'):
            os.makedirs(os.path.join(root, 'mods', name))
        open(os.path.join(root, 'mods', '1.48.0.0', 'a.mtmod'), 'w').close()
        open(os.path.join(root, 'mods', '1.48.0.0', 'b.mtmod'), 'w').close()
        with open(os.path.join(root, 'paths.xml'), 'w') as fh:
            fh.write('<root>\n  <Paths>\n'
                     '    <Path mask="*.mtmod" root="res">./mods/1.47.0.0</Path>\n'
                     '  </Paths>\n</root>\n')
        check(mod._client_version(root) == '1.47.0.0',
              'paths.xml gives the client patch version')
        picked = mod._version_dir(root)
        check(picked.endswith('1.47.0.0'),
              'paths.xml wins over mod counts (%s)' % (picked,))
    finally:
        shutil.rmtree(root, ignore_errors=True)



def test_send_raid_switch():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', sendRaid=False)
    auto._saveReplay([1, 2, 3], 10)
    auto._step()
    check(st.names() == [], 'sendRaid off -> no raid started (%r)' % (st.names(),))


def test_repeat_count_stops_after_n():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', repeatCount=1)
    auto._saveReplay([1, 2, 3], 10, 0)
    auto._step()
    check(st.names() == ['start'], 'first repeat start (%r)' % (st.names(),))
    st.resolve('start')(0, '', {})
    check(auto._replay.get('done') == 1, 'progress saved after ack (done=%r)'
          % (auto._replay.get('done'),))
    st.calls = []
    auto._pending = None
    auto._waitUntil = 0.0
    auto._step()
    check(st.names() == [], 'plan finished -> no second start (%r)' % (st.names(),))


def test_repeat_count_change_resets_progress():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', repeatCount=1)
    auto._saveReplay([1, 2, 3], 10, 1)
    auto._lastRepeatCount = 1
    auto._cfg = dict(auto._cfg)
    auto._cfg['repeatCount'] = 3
    auto._step()
    check(st.names() == ['start'], 'restarted after progress reset (%r)' % (st.names(),))
    check(auto._replay.get('done') == 0, 'progress restarted from zero (%r)'
          % (auto._replay.get('done'),))
    st.resolve('start')(0, '', {})
    check(auto._replay.get('done') == 1, 'ack bumps the counter (%r)'
          % (auto._replay.get('done'),))


def test_config_hot_reload():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    path = auto._configPath()
    data = dict(auto._cfg)
    data['feed'] = True
    open(path, 'w').write(json.dumps(data))
    auto._cfgMtime = os.path.getmtime(path)
    data['feed'] = False
    data['sendRaid'] = False
    time.sleep(0.01)
    open(path, 'w').write(json.dumps(data))
    os.utime(path, (time.time() + 5, time.time() + 5))
    auto._maybeReloadConfig()
    check(auto._cfg.get('feed') is False, 'hot reload applies feed=false')
    check(auto._cfg.get('sendRaid') is False, 'hot reload applies sendRaid=false')


def test_thousands():
    import mod_nyPetRaid as mod
    check(mod._thousands(1500) == u'1 500', 'thousands groups digits (%r)'
          % (mod._thousands(1500),))
    check(mod._thousands(6500000) == u'6 500 000', 'millions grouped (%r)'
          % (mod._thousands(6500000),))


def test_panel_labels():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    auto = fresh(mod)
    panel = mod._Panel(auto)
    text = panel._componentText(4)
    check(u'голды' in text, 'component 4 rendered as gold (%r)' % (text,))
    bonus = panel._bonusText({'freeXP': 60000})
    check(u'60 000' in bonus and u'свободного' in bonus or u'своб. опыта' in bonus,
          'bonus freeXP rendered (%r)' % (bonus,))
    label = panel._entryLabel(0, [4, 8, 13], 14400, {'freeXP': 60000})
    check(u'4 ч' in label and u'своб. опыта' in label,
          'history label has duration and reward (%r)' % (label,))


def test_panel_writes_config():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    auto._panel = mod._Panel(auto)
    auto._panel._options = [[], [1, 2, 3]]
    auto._panel._onChanged('ny.petraid',
                           {'modEnabled': True, 'feedPet': False, 'takeReward': True,
                            'sendRaid': False, 'useBoosts': False,
                            'repeatTimes': 3, 'raidChoice': 1})
    data = json.load(open(auto._configPath()))
    check(data.get('feed') is False, 'panel writes feed=false')
    check(data.get('sendRaid') is False, 'panel writes sendRaid=false')
    check(data.get('speedup') is False, 'panel writes speedup=false')
    check(data.get('repeatCount') == 3, 'panel writes repeatCount (got %r)'
          % (data.get('repeatCount'),))
    check(data.get('replaySlots') == [1, 2, 3], 'panel writes chosen slots (got %r)'
          % (data.get('replaySlots'),))
    check(data.get('recipePolicy') == 'repeat', 'panel forces repeat policy')



def test_panel_zero_means_infinite():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    auto._panel = mod._Panel(auto)
    auto._panel._options = [[], [1, 2, 3]]
    base = {'raidChoice': 1, 'feedPet': True, 'takeReward': True,
            'sendRaid': True, 'useBoosts': True, 'enabled': True,
            'repeatTimes': 0}
    auto._panel._onChanged('ny.petraid', dict(base))
    data = json.load(open(auto._configPath()))
    check(data.get('repeatCount') == 0, '0 means unlimited (%r)'
          % (data.get('repeatCount'),))
    base['repeatTimes'] = 4
    auto._panel._onChanged('ny.petraid', dict(base))
    data = json.load(open(auto._configPath()))
    check(data.get('repeatCount') == 4, 'N is stored as is (%r)'
          % (data.get('repeatCount'),))


def test_boost_status_from_server():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.ACTIVE
    st.boostAmount = 3
    auto = fresh(mod, repeatCount=2)
    auto._saveReplay([1, 2, 3], 10, 0)
    original = sys.modules.get('new_year.helpers.server_settings')
    fake = types.ModuleType('new_year.helpers.server_settings')

    class Settings(object):
        def get(self, name, default=None):
            if name == 'raid_config':
                return {'raidBoost': {'limit': 7, 'amount': 3},
                        'components': st.components}
            return default

    fake.getNewYearServerSettings = lambda: Settings()
    sys.modules['new_year.helpers.server_settings'] = fake
    try:
        text = auto._statusShort()
        check(u'\u0431 3/7' in text, 'short status shows boosts used/limit (%r)'
              % (text,))
        check(u'0/2' in text, 'short status shows plan progress (%r)' % (text,))
    finally:
        if original is not None:
            sys.modules['new_year.helpers.server_settings'] = original


def test_boost_counter_resets_daily():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod, boostPerDay=2)
    open(auto._boostPath(), 'w').write(json.dumps({'date': '2000-01-01', 'used': 9}))
    check(auto._boostUsedToday() == 0, 'yesterday counter is ignored (%r)'
          % (auto._boostUsedToday(),))

def test_status_summary():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'startTime': int(time.time()) - 60, 'duration': 7200,
                   'componentIDs': [1, 2, 3]}
    auto = fresh(mod, repeatCount=3, boostPerDay=2)
    auto._saveReplay([1, 2, 3], 10, 1)
    text = auto._statusSummary()
    check(u'поход' in text, 'summary mentions the raid (%r)' % (text,))
    check(u'1/3' in text, 'summary shows progress (%r)' % (text,))
    check(u'сделано' in text, 'summary has the plan header (%r)' % (text,))
    auto._cfg = dict(auto._cfg)
    auto._cfg['sendRaid'] = False
    check(u'отправка выключена' in auto._statusSummary(),
          'summary flags disabled sending')

def test_notify_uses_system_messages():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    messages = []
    sm = types.ModuleType('gui.SystemMessages')
    sm.SM_TYPE = type('SMType', (), {'Information': 1})
    sm.pushMessage = lambda text, type=None: messages.append(text)
    gui = types.ModuleType('gui')
    gui.SystemMessages = sm
    sys.modules['gui'] = gui
    sys.modules['gui.SystemMessages'] = sm
    try:
        auto._notify(u'тест')
        check(messages == [u'тест'], 'system message pushed (%r)' % (messages,))
    finally:
        sys.modules.pop('gui', None)
        sys.modules.pop('gui.SystemMessages', None)



def test_plan_switch_resets_counter():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', repeatCount=3, replaySlots=[4, 5, 6],
                 allowGold=1, maxGoldPerRaid=1000)
    auto._saveReplay([1, 2, 3], 10, 2)
    auto._step()
    check(st.names() == ['start'], 'new plan started (%r)' % (st.names(),))
    check(st.last('start')[1] == [4, 5, 6], 'started the chosen plan (%r)'
          % (st.last('start')[1],))
    check(auto._replay.get('done') == 0, 'counter restarted for the new plan (%r)'
          % (auto._replay.get('done'),))
    st.resolve('start')(0, '', {})
    check(auto._replay.get('done') == 1, 'successful start counts (+1) (%r)'
          % (auto._replay.get('done'),))


def test_failed_start_does_not_count():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', repeatCount=3)
    auto._saveReplay([1, 2, 3], 10, 0)
    auto._step()
    check(st.names() == ['start'], 'start sent (%r)' % (st.names(),))
    st.resolve('start')(1, 'Not enough resources', {})
    check(auto._replay.get('done') == 0, 'rejected start is not counted (%r)'
          % (auto._replay.get('done'),))


def test_pinned_plan_ignored_by_capture():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    controller = mod.dependency.instance('INewYearTamagotchiController')
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'componentIDs': [1, 2, 3], 'startTime': 1, 'duration': 3600}
    auto = fresh(mod, recipePolicy='repeat', replaySlots=[4, 5, 6])
    auto._saveReplay([4, 5, 6], 10, 1)
    auto._captureReplay(controller)
    check(auto._replay.get('slots') == [4, 5, 6],
          'pinned plan is not replaced by the running raid (%r)'
          % (auto._replay.get('slots'),))


def test_panel_initial_push_keeps_plan():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    cfg = dict(auto._cfg)
    cfg['replaySlots'] = [4, 5, 6]
    cfg['repeatCount'] = 3
    auto._writeConfig(cfg) if hasattr(auto, '_writeConfig') else None
    panel = mod._Panel(auto)
    panel._writeConfig(cfg)
    panel._baseline = {'enabled': True, 'feedPet': True, 'takeReward': True,
                       'sendRaid': True, 'useBoosts': True, 'repeatTimes': 3,
                       'raidChoice': 0}
    panel._onChanged('ny.petraid', dict(panel._baseline))
    data = json.load(open(auto._configPath()))
    check(data.get('replaySlots') == [4, 5, 6],
          'initial push does not wipe the chosen plan (%r)'
          % (data.get('replaySlots'),))



def test_panel_template_registers():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod)
    made = {'template': None}

    class Templates(object):
        def __getattr__(self, name):
            if name.startswith('create'):
                return lambda *a, **kw: {'type': name, 'args': a, 'kwargs': kw}
            raise AttributeError(name)

    class Api(object):
        def setModTemplate(self, linkage, template, callback=None, hotkeys=None):
            made['template'] = template
            made['linkage'] = linkage
            made['callback'] = callback

    fake = types.ModuleType('gui.modsSettingsApi')
    fake.templates = Templates()
    fake.g_modsSettingsApi = Api()
    gui = types.ModuleType('gui')
    gui.modsSettingsApi = fake
    sys.modules['gui'] = gui
    sys.modules['gui.modsSettingsApi'] = fake
    try:
        panel = mod._Panel(auto)
        panel.tryRegister(attempt=6)
        check(made['template'] is not None, 'panel template was registered')
        check(made['linkage'] == 'ny.petraid', 'registered under the mod linkage (%r)'
              % (made.get('linkage'),))
        texts = []
        for column in ('column1', 'column2'):
            for control in made['template'].get(column) or []:
                for arg in control.get('args') or ():
                    if isinstance(arg, basestring):
                        texts.append(arg)
        check(any(u'\u0421\u0442\u0430\u0442\u0443\u0441' in text for text in texts),
              'status label is a plain string, not a broken call')
        check(panel._registered, 'panel marked as registered')
    finally:
        sys.modules.pop('gui.modsSettingsApi', None)
        sys.modules.pop('gui', None)



def _panel_stub(made):
    class Templates(object):
        def __getattr__(self, name):
            if name.startswith('create'):
                return lambda *a, **kw: {'type': name, 'args': a, 'kwargs': kw}
            raise AttributeError(name)

    class Api(object):
        def setModTemplate(self, linkage, template, callback=None, hotkeys=None):
            made['template'] = template
            made['linkage'] = linkage

    fake = types.ModuleType('gui.modsSettingsApi')
    fake.templates = Templates()
    fake.g_modsSettingsApi = Api()
    gui = types.ModuleType('gui')
    gui.modsSettingsApi = fake
    sys.modules['gui'] = gui
    sys.modules['gui.modsSettingsApi'] = fake
    return gui, fake


def _panel_unstub():
    sys.modules.pop('gui.modsSettingsApi', None)
    sys.modules.pop('gui', None)


def test_panel_waits_for_raid_data():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidData = {}
    auto = fresh(mod)
    made = {}
    gui, fake = _panel_stub(made)
    try:
        panel = mod._Panel(auto)
        panel.tryRegister(attempt=0)
        check(made.get('template') is None,
              'no template while the raid data is not loaded yet')
        check(any(call[0] == 'callback' for call in st.calls),
              'registration is retried later (%r)' % (st.names(),))
    finally:
        _panel_unstub()


def test_history_keeps_same_slots_twice():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'startTime': 1000, 'duration': 3600, 'componentIDs': [1, 2, 3]}
    auto = fresh(mod)
    folder = os.path.dirname(auto._log.path)
    path = os.path.join(folder, 'raccoon-rewards.jsonl')
    rows = [
        {'at': '2026-12-07 10:15:00', 'result': 0, 'receipt': '10',
         'slots': [1, 2, 3], 'duration': 14400, 'bonus': []},
        {'at': '2026-12-07 15:16:00', 'result': 0, 'receipt': '10',
         'slots': [1, 2, 3], 'duration': 14400, 'bonus': []},
    ]
    fh = open(path, 'wb')
    try:
        for row in rows:
            fh.write(json.dumps(row) + '\n')
    finally:
        fh.close()
    panel = mod._Panel(auto)
    history = panel._history()
    check(len(history) >= 2, 'two raids with the same slots are both listed (%r)'
          % ([item['when'] for item in history],))



def test_modslist_row_uses_short_status():
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'startTime': int(time.time()) - 60, 'duration': 3600,
                   'componentIDs': [1, 2, 3]}
    auto = fresh(mod, repeatCount=2)
    auto._saveReplay([1, 2, 3], 10, 1)
    calls = []

    class ListApi(object):
        def addModification(self, **kwargs):
            calls.append(('add', kwargs))

        def updateModification(self, **kwargs):
            calls.append(('upd', kwargs))

    view = types.ModuleType('gui.modsSettingsApi.view')
    view.loadView = lambda api: None
    settings_fake = types.ModuleType('gui.modsSettingsApi')
    settings_fake.g_modsSettingsApi = object()
    settings_fake.view = view
    list_fake = types.ModuleType('gui.modsListApi')
    list_fake.g_modsListApi = ListApi()
    gui = types.ModuleType('gui')
    gui.modsSettingsApi = settings_fake
    gui.modsListApi = list_fake
    sys.modules['gui'] = gui
    sys.modules['gui.modsSettingsApi'] = settings_fake
    sys.modules['gui.modsSettingsApi.view'] = view
    sys.modules['gui.modsListApi'] = list_fake
    try:
        entry = mod._ModsListEntry(auto)
        check(entry.update(), 'row accepted')
        kwargs = calls[0][1]
        check(kwargs['id'] == 'ny.petraid', 'row id (%r)' % (kwargs['id'],))
        check(kwargs['name'] == u'вРотЕнот', 'row name (%r)' % (kwargs['name'],))
        check(len(kwargs['description']) <= 32, 'description is short (%r)'
              % (kwargs['description'],))
        check(callable(kwargs['callback']), 'callback is callable')
        check(kwargs['lobby'] and kwargs['login'] and kwargs['enabled'],
              'row is enabled for lobby and login')
        entry.update()
        check(len(calls) == 1, 'unchanged text is not pushed twice (%r)'
              % (len(calls),))
    finally:
        for name in ('gui.modsListApi', 'gui.modsSettingsApi.view',
                     'gui.modsSettingsApi', 'gui'):
            sys.modules.pop(name, None)


def test_feed_reserve_holds_level_with_margin():
    env = setup()
    import mod_nyPetRaid as mod
    fake_client.makeConfig  # silence linters
    # level 3 point = 3001 (as in the game config), bar ends at 9750
    levels = [0, 1, 3001, 6001]
    st = fake_client.STATE
    st.config = fake_client.makeConfig(3001, {
        'satiety': fake_client._fakeIndicator('satiety', 9750, 100, levels=levels)})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 40}

    def playerInfo(value):
        st.playerInfo = fake_client.makePlayerInfo({'satiety': value})

    playerInfo(6337.0)
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['activateItem'],
          'just above the level point still gets fed (%r)' % (st.names(),))
    amount = st.last('activateItem')[2]
    check(amount == 16,
          'tops up to the hold point (7875-6337)/100 = 15.4 -> 16 items (%r)'
          % (amount,))
    check(st.last('activateItem')[1] == 101, 'satiety item is used')

    st.calls = []
    playerInfo(9700.0)
    auto = fresh(mod)
    auto._step()
    check('activateItem' not in st.names(),
          'near the top of the level nothing is fed (%r)' % (st.names(),))

    st.calls = []
    playerInfo(8000.0)
    auto = fresh(mod)
    auto._step()
    check('activateItem' not in st.names(),
          'above the reserve nothing is fed (%r)' % (st.names(),))

    st.calls = []
    playerInfo(6800.0)
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['activateItem'],
          'below the reserve feeding starts (%r)' % (st.names(),))

    st.calls = []
    playerInfo(6337.0)
    auto = fresh(mod, feedReserve=1)
    auto._step()
    check(st.names() == [],
          'with feedReserve=1 a value above the level start is left alone (%r)'
          % (st.names(),))


def test_hold_point_math():
    env = setup()
    import mod_nyPetRaid as mod
    auto = fresh(mod)
    check(auto._holdPoint(None, 6001, 9750) == 7875,
          'default reserve is half of the level span (%r)'
          % (auto._holdPoint(None, 6001, 9750),))
    auto2 = fresh(mod, feedReserve=5000)
    check(auto2._holdPoint(None, 6001, 9750) == 9750,
          'reserve is capped by maxPoints (%r)' % (auto2._holdPoint(None, 6001, 9750),))
    auto3 = fresh(mod, feedReserve=1)
    check(auto3._holdPoint(None, 6001, 9750) == 6001,
          'feedReserve=1 means the strict level point (%r)'
          % (auto3._holdPoint(None, 6001, 9750),))
    auto4 = fresh(mod)
    check(auto4._holdPoint(None, 300, 0) == 375,
          'no maxPoints -> quarter of the level point (%r)'
          % (auto4._holdPoint(None, 300, 0),))

def test_feeds_while_raid_is_active():
    """The pet degrades during the raid: feeding must not wait for idle."""
    env = setup()
    import mod_nyPetRaid as mod
    fake_client.makeConfig
    st = fake_client.STATE
    levels = [0, 1, 3001, 6001]
    st.config = fake_client.makeConfig(6001, {
        'satiety': fake_client._fakeIndicator('satiety', 9750, 3000, levels=levels)})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 6337.5})
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'startTime': int(time.time()) - 60, 'duration': 18000,
                   'componentIDs': [35, 38, 38]}
    st.boostAmount = 0
    st.currency = {'satiety': 13}
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['activateItem'],
          'active raid + hungry pet -> feed (%r)' % (st.names(),))
    check(st.last('activateItem')[1:] == (101, 1),
          'one apple tops the pet above the reserve (%r)' % (st.last('activateItem'),))

    # boost is spent once feeding is done
    st.calls = []
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 9000.0})
    st.boostAmount = 2
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['speedup'],
          'active raid, pet is fine -> boost only (%r)' % (st.names(),))

    # finished raid: reward first, but a hungry pet is fed too
    st.calls = []
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 3100.0})
    st.raidState = env.RaidState.FINISHED
    auto = fresh(mod)
    auto._step()
    check(st.names() == ['activateItem'],
          'finished raid with a hungry pet -> feed first (%r)' % (st.names(),))

    # feeding off -> the raid still works
    st.calls = []
    st.raidState = env.RaidState.ACTIVE
    auto = fresh(mod, feed=False)
    auto._step()
    check('activateItem' not in st.names(),
          'feed=false disables feeding during the raid (%r)' % (st.names(),))


def test_all_three_indicators_fed_in_one_tick():
    """The economy bonus sums all indicators: never feed just one per tick."""
    env = setup()
    import mod_nyPetRaid as mod
    fake_client.makeConfig
    st = fake_client.STATE
    levels = [0, 1, 3001, 6001]
    st.config = fake_client.makeConfig(6001, {
        'activity': fake_client._fakeIndicator('activity', 9750, 3000, levels=levels),
        'food': fake_client._fakeIndicator('food', 9750, 3000, levels=levels),
        'fun': fake_client._fakeIndicator('fun', 9750, 3000, levels=levels)})
    st.playerInfo = fake_client.makePlayerInfo(
        {'activity': 5716.8, 'food': 5508.06, 'fun': 5531.72})
    st.raidState = env.RaidState.ACTIVE
    st.raidData = {'startTime': int(time.time()) - 60, 'duration': 18000,
                   'componentIDs': [35, 38, 38]}
    st.boostAmount = 0
    st.currency = {'activity': 13, 'food': 13, 'fun': 12}
    auto = fresh(mod)
    auto._step()
    feeds = [c for c in st.calls if c[0] == 'activateItem']
    items = sorted(c[1] for c in feeds)
    check(items == [1, 2, 103],
          'all three indicators get one item each in a single tick (%r)' % (st.calls,))
    check(auto._waitUntil > time.time(),
          'one batch sets a single cooldown after all three')
    # the next tick must not repeat the same feeding
    st.calls = []
    auto._step()
    check([c for c in st.calls if c[0] == 'activateItem'] == [],
          'cooldown blocks a second batch (%r)' % (st.calls,))


def test_panel_settings_apply_immediately():
    """The panel must switch sendRaid off at once, and never turn it back on."""
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(300, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 5000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 50}
    st.components = {1: {'credits': 100}}
    st.meta = {'disclosedReceipts': {'public': {
        '9': {'slots': [1, 1, 1], 'rewards': [{'duration': 3600}], 'weight': 1.0}}},
        'receiptLimits': {}, 'raidStatistics': {}}
    env.inventory.update({'credits': 10 ** 7})
    auto = fresh(mod, sendRaid=True)
    panel = mod._Panel(auto)
    panel._options = [[], [1, 1, 1]]
    panel._baseline = {'enabled': True, 'feedPet': True, 'takeReward': True,
                       'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
                       'raidChoice': 0}
    panel._applied = {}

    # 1. real bool from the flash
    panel._onChanged({'enabled': True, 'feedPet': True, 'takeReward': True,
                      'sendRaid': False, 'useBoosts': True, 'repeatTimes': 0,
                      'raidChoice': 1})
    check(panel._readConfig()['sendRaid'] is False,
          'unchecked box is written to the config at once (%r)'
          % (panel._readConfig()['sendRaid'],))
    check(panel._readConfig()['replaySlots'] == [1, 1, 1],
          'the chosen raid is saved too')

    # 2. the mod follows the config on the next tick, no restart
    auto._cfg = panel._readConfig()
    st.calls = []
    auto._step()
    check('start' not in st.names(),
          'after unchecking, no raid is sent (%r)' % (st.names(),))

    # 3. a string from the flash must not be read as true
    panel._onChanged({'enabled': True, 'feedPet': True, 'takeReward': True,
                      'sendRaid': 'false', 'useBoosts': True, 'repeatTimes': 0,
                      'raidChoice': 1})
    check(panel._readConfig()['sendRaid'] is False,
          "'false' as a string stays false (%r)" % (panel._readConfig()['sendRaid'],))

    # 4. the same push again is a no-op, not a rewrite
    panel._onChanged({'enabled': True, 'feedPet': True, 'takeReward': True,
                      'sendRaid': 'false', 'useBoosts': True, 'repeatTimes': 0,
                      'raidChoice': 1})
    check(panel._readConfig()['sendRaid'] is False, 'a repeated push keeps the value')

    # 5. a real re-enable works right away
    panel._onChanged({'enabled': True, 'feedPet': True, 'takeReward': True,
                      'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
                      'raidChoice': 1})
    check(panel._readConfig()['sendRaid'] is True, 're-enabling works at once')
    auto._cfg = panel._readConfig()
    st.calls = []
    auto._step()
    check('start' in st.names(),
          'after enabling, the raid is sent on the next tick (%r)' % (st.names(),))




def test_panel_payload_shapes():
    """Whatever shape the API passes, the checkbox state must win."""
    env = setup()
    mod = import_mod()
    st = env.state
    st.config = fake_client.makeConfig(300, {
        'satiety': fake_client._fakeIndicator('satiety', 6000, 100,
                                             levels=[0, 1000, 2000, 3000])})
    st.playerInfo = fake_client.makePlayerInfo({'satiety': 5000})
    st.raidState = env.RaidState.NOT_ACTIVE
    st.currency = {'satiety': 50}
    auto = fresh(mod, sendRaid=True)
    panel = mod._Panel(auto)
    panel._options = [[], [1, 1, 1]]
    panel._baseline = {'enabled': True, 'feedPet': True, 'takeReward': True,
                       'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
                       'raidChoice': 0}
    panel._applied = {}
    # the API passes the old settings dict first and the new one second
    oldbox = {'enabled': True, 'feedPet': True, 'takeReward': True,
              'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0, 'raidChoice': 1}
    newbox = dict(oldbox, sendRaid=False)
    panel._onChanged(oldbox, newbox)
    check(panel._readConfig()['sendRaid'] is False,
          'the newer dict wins over the older one (%r)' % (panel._readConfig()['sendRaid'],))

    # the API passes the linkage string first
    panel._onChanged('ny.petraid', dict(newbox, sendRaid=False))
    check(panel._readConfig()['sendRaid'] is False, 'linkage first still works')

    # an empty or broken payload must not touch the config
    panel._onChanged('ny.petraid')
    panel._onChanged(None, 'nope')
    check(panel._readConfig()['sendRaid'] is False,
          'a payload without values changes nothing')

    # numbers and strings are accepted for the checkboxes
    panel._onChanged(dict(newbox, sendRaid=0, useBoosts=1, feedPet='true',
                          takeReward='false'))
    cfg = panel._readConfig()
    check(cfg['sendRaid'] is False, '0 keeps sendRaid off (%r)' % (cfg['sendRaid'],))
    check(cfg['receiveReward'] is False, "'false' turns rewards off (%r)'"
          % (cfg['receiveReward'],))
    check(cfg['speedup'] is True, '1 turns boosts on (%r)' % (cfg['speedup'],))


def test_command_identity_and_result():
    setup()
    mod = import_mod()
    auto = fresh(mod, sendRaid=False)
    auto._lastStart = ('repeat', [4, 8, 35], None)
    notes, replies = [], []
    auto._notify = notes.append
    auto._cmd('start', replies.append)
    replies[0](-1, '', None)
    check(not auto._replay and not notes, 'negative result with empty text is failure')
    auto._cmd('start', replies.append)
    replies[0](0, '', None)
    check(auto._pending == 'start' and not notes, 'stale reply cannot clear newer start')
    replies[1](0, '', None)
    replies[1](0, '', None)
    check(auto._replay['done'] == 1, 'duplicate success counted only once')
    auto._cmd('receive', replies.append)
    replies[-1](0, '', {})
    check(notes[-1] == u'вРотЕнот: награда получена', 'no promise to send another raid')
    auto._cmd('speedup', lambda cb: 1 / 0)
    check(not auto._pending and auto._waitUntil > time.time() + 290, 'local error backoff')


def _machineSetup(fruit, coins, exchange=True, spin=True):
    st = setup().state
    mod = import_mod()
    auto = fresh(mod, sendRaid=False, autoExchange=exchange, autoSpin=spin)
    mod._Panel(auto)._writeConfig(auto._cfg)
    bag, module = fake_client.Bag, fake_client._module
    for base in ('gui', 'new_year.gui'):
        for suffix in ('', '.shared', '.shared.gui_items', '.shared.gui_items.processors'):
            module(base + suffix)
    m = bag(getMandarinTokenCount=fruit, getGiftMachineTokenCount=coins,
            canBuyCoin=True, isMachineBusy=False, isMachineActivated=False,
            price=1000, active=True, calls=[], waiting=[], box=object())
    sk = sys.modules['new_year.skeletons.new_year']
    sk.INewYearCurrencyController = sk.INewYearSurpriseMachine = 'machine'
    previous = mod.dependency.instance
    cache = previous('IItemsCache')
    cache.items = bag(tokens=bag(getLootBoxByID=lambda i: m.box if i == 42 else None))
    mod.dependency.instance = lambda key: m if key == 'machine' else previous(key)
    sys.modules['new_year.helpers.server_settings'].getNewYearMachineConfig = lambda: bag(
        isEnabled=lambda: m.active, getCoinPrice=lambda: m.price)
    module('new_year.gui.shared.ny_machine_helper', getMachineLootboxToken=lambda: 'coin')
    module('lootboxes_common', makeLootboxID=lambda t: 42 if t == 'coin' else None)

    def processor(op, count):
        def request():
            m.calls.append((op, count))
        return bag(request=request)

    def adisp(fn):
        def start():
            gen = fn()
            next(gen)
            m.waiting.append(gen)
        return start

    def resolve(ok=True, bonus=None):
        try:
            m.waiting.pop(0).send(bag(success=ok, auxData={'bonus': bonus or []}))
        except StopIteration:
            pass
    m.resolve = resolve
    module('adisp', adisp_process=adisp)
    module('new_year.gui.shared.gui_items.processors.ny_processor',
           BuyMachineCoinsProcessor=lambda n: processor('exchange', n))
    module('gui.shared.gui_items.processors.loot_boxes',
           LootBoxOpenProcessor=lambda box, n: processor('spin' if box is m.box else 'bad', n))
    return auto, m, st


def test_machine_cycle():
    auto, m, st = _machineSetup(999, 0)
    auto._machineTick()
    check(not m.calls and st.last('callback')[1] == 3.0, '999 waits and reschedules')
    m.getMandarinTokenCount = 3500
    for n in range(3):
        auto._machineStep()
        auto._machineStep()
        check(m.calls == [('exchange', 1), ('spin', 1)] * n + [('exchange', 1)],
              'one exchange before reply')
        m.resolve()
        auto._machineStep()
        m.getGiftMachineTokenCount += 1
        auto._machineStep()
        check(not m.waiting, 'waits for both balances after purchase')
        m.getMandarinTokenCount -= 1000
        auto._machineStep()
        m.resolve()
        auto._machineStep()
        check(not m.waiting, 'no duplicate spin on stale balance')
        m.getGiftMachineTokenCount -= 1
    auto._machineStep()
    check(m.calls == [('exchange', 1), ('spin', 1)] * 3 and not m.waiting,
          '3500 -> three exchanges, three spins, 500 left')


def test_machine_guards():
    auto, m, st = _machineSetup(1000, 0)
    for key, value in [('active', False), ('price', 999), ('price', 1001),
                       ('canBuyCoin', False), ('isMachineBusy', True), ('isMachineActivated', True)]:
        old = getattr(m, key)
        setattr(m, key, value)
        auto._machineStep()
        setattr(m, key, old)
    st.synced = False
    auto._machineStep()
    st.synced = True
    mod = import_mod()
    player = mod.BigWorld.player
    try:
        mod.BigWorld.player = lambda: None
        auto._machineStep()
    finally:
        mod.BigWorld.player = player
    check(not m.calls, 'no spending outside garage, at other rates or while locked')
    auto._machineStep()
    check(m.calls == [('exchange', 1)], 'exactly 1000 can be exchanged')
    m.resolve(False)
    auto._machineStep()
    check(len(m.calls) == 1 and auto._machineRetry > time.time(), 'server refusal pauses')


def test_machine_independent_switches():
    auto, m, st = _machineSetup(1000, 2, False, True)
    auto._machineStep()
    m.resolve(True, [{'tokens': {'coin': {'count': 1}}}])
    for n in (2, 1):
        auto._machineStep()
        m.resolve()
        m.getGiftMachineTokenCount -= 1
    auto._machineStep()
    check(m.calls == [('spin', 1)] * 3, 'existing and refunded coins only')
    auto, m, st = _machineSetup(1000, 2, True, False)
    auto._machineStep()
    check(m.calls == [('exchange', 1)], 'exchange only')
    auto, m, st = _machineSetup(1000, 1)
    panel = import_mod()._Panel(auto)
    panel._onChanged(dict(autoExchange=False, autoSpin=False))
    auto._machineStep()
    check(not m.calls, 'on-disk stop effective immediately')
    panel._onChanged(dict(autoExchange=True, autoSpin=True))
    saved = panel._readConfig()
    check(saved['autoExchange'] and saved['autoSpin'] and not saved['sendRaid'],
          'machine panel flags independent from raid switch')


class _FakeEvent(object):
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        if handler in self.handlers:
            self.handlers.remove(handler)
        return self

    def __call__(self, *args):
        for handler in list(self.handlers):
            handler(*args)


class _StoredSettingsApi(object):
    """Mirrors izeberg ModsSettingsAPI: the stored page is replaced only
    when settingsVersion grows (api.py:compareTemplates)."""

    def __init__(self):
        self.stored = {}
        self.settings = {}
        self.onWindowOpened = _FakeEvent()
        self.onSettingsChanged = _FakeEvent()
        self.pushes = 0

    def setModTemplate(self, linkage, template, callback=None, buttonHandler=None):
        self.pushes += 1
        old = self.stored.get(linkage)
        if old is None or template.get('settingsVersion') > old.get('settingsVersion'):
            self.stored[linkage] = template
            self.settings[linkage] = {}
        if callback is not None:
            self.onSettingsChanged += callback
        return self.settings.get(linkage)


def _live_panel_stub(api):
    class Templates(object):
        def __getattr__(self, name):
            if name.startswith('create'):
                return lambda *a, **kw: {'type': name, 'args': a, 'kwargs': kw}
            raise AttributeError(name)

    fake = types.ModuleType('gui.modsSettingsApi')
    fake.templates = Templates()
    fake.g_modsSettingsApi = api
    gui = types.ModuleType('gui')
    gui.modsSettingsApi = fake
    sys.modules['gui'] = gui
    sys.modules['gui.modsSettingsApi'] = fake


def _radio_labels(template):
    for control in template.get('column2') or []:
        if control.get('type') == 'createRadioButtonGroup':
            return list(control['args'][2])
    return []


def test_panel_refreshes_live_history_on_open():
    """The page must not freeze on the first launch's history."""
    env = setup()
    mod = import_mod()
    st = _receiptSetup(env)
    now = int(time.time())
    st.meta['raidStatistics'] = {
        '0': {'components': [1, 2, 3], 'startTime': now - 4 * 86400,
              'bonus': {'credits': 15000}}}
    st.raidData = {}
    auto = fresh(mod)
    folder = os.path.dirname(auto._log.path)
    row = {'at': '2026-12-12 19:28:00', 'result': 0, 'receipt': None,
           'slots': [1, 2, 3], 'duration': 8000, 'bonus': []}
    fh = open(os.path.join(folder, 'raccoon-rewards.jsonl'), 'wb')
    try:
        fh.write(json.dumps(row) + '\n')
    finally:
        fh.close()
    api = _StoredSettingsApi()
    _live_panel_stub(api)
    try:
        panel = mod._Panel(auto)
        panel.tryRegister(attempt=6)
        first = api.stored.get('ny.petraid')
        check(first is not None, 'page registered')
        check(first['settingsVersion'] > 9,
              'settingsVersion is no longer the frozen 9 (%r)'
              % (first.get('settingsVersion'),))
        check(len(_radio_labels(first)) == 3, 'only old history is listed yet (%r)'
              % (_radio_labels(first),))
        check(api.onWindowOpened.handlers == [panel._onWindowOpened],
              'window-open hook installed (%r)' % (api.onWindowOpened.handlers,))

        # the player starts a raid while the client is running
        st.meta['raidStatistics']['1'] = {
            'components': [4, 5, 6], 'startTime': now - 5,
            'bonus': {'freeXP': 50000}}
        st.raidData = {'state': 0, 'startTime': now - 5, 'duration': 12000,
                       'componentIDs': [4, 5, 6]}
        api.onWindowOpened()
        second = api.stored.get('ny.petraid')
        labels = _radio_labels(second)
        check(second is not first, 'stored page replaced with fresh history')
        check(second['settingsVersion'] > first['settingsVersion'],
              'settingsVersion grows on refresh (%r > %r)'
              % (second['settingsVersion'], first['settingsVersion']))
        check(any(u'идёт сейчас' in text for text in labels),
              'running raid is offered as the newest entry (%r)' % (labels,))
        check(len(labels) == 4, 'new raid is listed too (%r)' % (labels,))
        pushes = api.pushes
        api.onWindowOpened()
        check(api.pushes == pushes, 'unchanged page is not pushed twice')
        check(len(api.onSettingsChanged.handlers) == 1,
              'change callback stays subscribed once (%d)'
              % len(api.onSettingsChanged.handlers))
        # the choice behind the fresh entry still maps to its slots
        panel._onChanged({'raidChoice': 1, 'repeatTimes': 0,
                          'sendRaid': True, 'feedPet': True,
                          'takeReward': True, 'useBoosts': True,
                          'enabled': True})
        check(panel._readConfig()['replaySlots'] == [4, 5, 6],
              'new entry maps to its slots (%r)'
              % (panel._readConfig().get('replaySlots'),))
    finally:
        _panel_unstub()


def test_panel_gold_checkbox_writes_allow_gold():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod, allowGold=0)
    panel = mod._Panel(auto)
    panel._options = [[], [1, 2, 3]]
    base = {'enabled': True, 'feedPet': True, 'takeReward': True,
            'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
            'raidChoice': 1, 'allowGold': False}
    panel._baseline = dict(base)
    panel._applied = {}
    panel._onChanged('ny.petraid', dict(base))
    data = json.load(open(auto._configPath()))
    check(data.get('allowGold') == 0 and not isinstance(data.get('allowGold'), bool),
          'unchecked gold box keeps allowGold=0 (%r)' % (data.get('allowGold'),))
    panel._onChanged('ny.petraid', dict(base, allowGold=True))
    data = json.load(open(auto._configPath()))
    check(data.get('allowGold') == 1 and not isinstance(data.get('allowGold'), bool),
          'checked gold box stores int allowGold=1 (%r)' % (data.get('allowGold'),))
    panel._onChanged('ny.petraid', dict(base, allowGold='false'))
    data = json.load(open(auto._configPath()))
    check(data.get('allowGold') == 0, "'false' as a string turns gold off (%r)"
          % (data.get('allowGold'),))
    panel._onChanged('ny.petraid', dict(base, allowGold=1))
    data = json.load(open(auto._configPath()))
    check(data.get('allowGold') == 1, 'numeric 1 also enables gold (%r)'
          % (data.get('allowGold'),))


def test_panel_gold_checkbox_in_template():
    env = setup()
    import mod_nyPetRaid as mod
    _receiptSetup(env)
    auto = fresh(mod, allowGold=1)
    made = {}
    gui, fake = _panel_stub(made)
    try:
        panel = mod._Panel(auto)
        panel._writeConfig(dict(auto._cfg))
        panel.tryRegister(attempt=6)
        controls = []
        for column in ('column1', 'column2'):
            controls.extend(made['template'].get(column) or [])
        gold = [c for c in controls
                if c.get('type') == 'createCheckbox' and c['args'][1] == 'allowGold']
        check(len(gold) == 1, 'gold checkbox is in the settings template (%r)' % (gold,))
        check(gold and gold[0]['args'][2] is True,
              'template shows the box ticked for allowGold=1 (%r)'
              % (gold[0]['args'][2] if gold else None,))
        check(panel._baseline.get('allowGold') is True,
              'baseline carries allowGold (%r)' % (panel._baseline.get('allowGold'),))
    finally:
        _panel_unstub()


def test_panel_gold_checkbox_unblocks_repeat():
    """A repeat that needs gold stays blocked until the box is ticked."""
    env = setup()
    import mod_nyPetRaid as mod
    st = _receiptSetup(env)
    st.raidState = env.RaidState.NOT_ACTIVE
    auto = fresh(mod, recipePolicy='repeat', allowGold=0)
    auto._saveReplay([4, 5, 6], 11, 0)
    auto._step()
    check(st.names() == [], 'gold raid is not sent while allowGold=0 (%r)' % (st.names(),))
    panel = mod._Panel(auto)
    panel._options = [[], [4, 5, 6]]
    base = {'enabled': True, 'feedPet': True, 'takeReward': True,
            'sendRaid': True, 'useBoosts': True, 'repeatTimes': 0,
            'raidChoice': 1, 'allowGold': False}
    panel._baseline = dict(base)
    panel._applied = {}
    panel._onChanged('ny.petraid', dict(base, allowGold=True))
    auto._cfg = panel._readConfig()
    st.calls = []
    auto._step()
    check(st.names() == ['start'], 'after ticking the gold box the raid is sent (%r)'
          % (st.names(),))
    check(st.last('start')[1] == [4, 5, 6],
          'the same gold raid is repeated (%r)' % (st.last('start')[1],))


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith('test_')]
    for test in tests:
        print('\n== %s' % test.__name__)
        test()
    print('\n%d failures' % len(FAILURES))
    if FAILURES:
        sys.exit(1)


if __name__ == '__main__':
    main()