# -*- coding: utf-8 -*-
"""Minimal fake WoT client for offline tests of mod_nyPetRaid."""
import sys
import types


class Bag(object):

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    def __repr__(self):
        return '<Bag %s>' % self.__dict__


def _module(name, **attrs):
    mod = types.ModuleType(name)
    mod.__path__ = []
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


class State(object):
    """Everything the tests flip between cases."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.registry = {}
        self.raidState = 2                  # NOT_ACTIVE
        self.raidData = {}
        self.boostAmount = 0
        self.meta = {'disclosedReceipts': {}, 'receiptLimits': {}, 'raidStatistics': {}}
        self.config = None
        self.playerInfo = None
        self.currency = {}
        self.components = {}
        self.synced = True
        self.locked = set()
        self.calls = []
        self.callbacks = []

    def call(self, name, *args):
        self.calls.append((name,) + tuple(args))

    def names(self):
        return [c[0] for c in self.calls]

    def last(self, name):
        for call in reversed(self.calls):
            if call[0] == name:
                return call
        raise AssertionError('no %r call in %r' % (name, self.calls))

    def resolve(self, name):
        for call in reversed(self.callbacks):
            if call[0] == name:
                return call[1]
        raise AssertionError('no %r callback' % name)


STATE = State()


def _fakeIndicator(name, maxPoints=6000, scalePoint=100, itemId=None, levels=None):
    item = Bag(id=itemId if itemId is not None else {'satiety': 101, 'comfort': 102,
                                                     'activity': 103,
                                                     'food': 1, 'fun': 2}[name],
               scalePoint=scalePoint, dynCurrencyCode='ny_' + name, price=0,
               currency='gold')
    if levels is None:
        levels = []
    else:
        levels = [Bag(state=index, points=points, degradation=100, debPercent=0.0,
                      loyalty=0) for index, points in enumerate(levels)]
    return Bag(maxPoints=maxPoints, levels=levels, item=item)


def makeProvider():
    provider = Bag()
    provider.config = STATE.config
    provider.playerInfo = STATE.playerInfo
    provider.isValidConfig = STATE.config is not None

    def isIndicatorLocked(name):
        return name in STATE.locked

    def getIndicatorCurrency(name):
        return STATE.currency.get(name, 0)

    provider.isIndicatorLocked = isIndicatorLocked
    provider.getIndicatorCurrency = getIndicatorCurrency
    return provider


def makeConfig(raidScalePoint, indicators):
    return Bag(raidScalePoint=raidScalePoint, indicators=indicators,
               startTime=0.0, endTime=0.0, currentSeason=None)


def makePlayerInfo(indicators, lastUpdateTime=1700000000):
    return Bag(indicators=indicators, lastUpdateTime=lastUpdateTime,
               indicatorsRaw=indicators)


def makeController():
    controller = Bag()

    def getRaidState():
        return STATE.raidState

    def getRaidData():
        return dict(STATE.raidData)

    def getRaidMetaData():
        return dict(STATE.meta)

    def getRaidBoostAmount():
        return STATE.boostAmount

    controller.getRaidState = getRaidState
    controller.getRaidData = getRaidData
    controller.getRaidMetaData = getRaidMetaData
    controller.getRaidBoostAmount = getRaidBoostAmount
    return controller


def makeProcessor():
    processor = Bag()

    def make(name):
        def spy(*args):
            state = STATE
            callback = None
            if args and callable(args[-1]):
                callback = args[-1]
                args = args[:-1]
            state.call(name, *args)
            if callback is not None:
                state.callbacks.append((name, callback))
            return Bag()
        return spy

    processor.startTamagotchiRaid = make('start')
    processor.receiveTamagotchiRaidReward = make('receive')
    processor.useTamagotchiRaidSpeedup = make('speedup')
    processor.setCommandProxy = lambda account: None
    return processor


def makeWebRequester():
    requester = Bag()

    def activateItem(itemId, count):
        STATE.call('activateItem', itemId, count)

    def buyItems(items):
        STATE.call('buyItems', items)

    def requestPlayerInfo(callback=None):
        STATE.call('requestPlayerInfo')

    requester.activateItem = activateItem
    requester.buyItems = buyItems
    requester.requestPlayerInfo = requestPlayerInfo
    return requester


def makeFactory():
    factory = Bag()
    factory.getProcessor = lambda: makeProcessor()
    factory.getRaidRequester = lambda: Bag(getCurrentRaid=lambda: {})
    return factory


def makeHelpers():
    """Resource checks with a tiny inventory model."""

    def collect(components, slots):
        reserved = {}
        for componentId in slots:
            data = components.get(componentId) or {}
            bonus = data.get('bonus', data) or {}
            for key in ('gold', 'credits', 'crystal', 'tokens'):
                if key in bonus:
                    value = bonus[key]
                    if key == 'tokens':
                        value = sum(int(v.get('count', 1)) for v in value.values())
                    reserved[key] = reserved.get(key, 0) + int(value)
                    break
        return reserved

    inventory = {}

    def isEnabled(bonus, reservedResources=None):
        reservedResources = reservedResources or {}
        for key in ('gold', 'credits', 'crystal'):
            if key in bonus:
                return inventory.get(key, 0) - reservedResources.get(key, 0) >= bonus[key]
        if 'tokens' in bonus:
            count = sum(int(v.get('count', 1)) for v in bonus['tokens'].values())
            return inventory.get('tokens', 0) - reservedResources.get('tokens', 0) >= count
        return False

    def subtract(reserved, bonus):
        for key in ('gold', 'credits', 'crystal', 'tokens'):
            if key in bonus:
                value = bonus[key]
                if key == 'tokens':
                    value = sum(int(v.get('count', 1)) for v in value.values())
                reserved[key] = max(0, reserved.get(key, 0) - int(value))
                break
        return reserved

    isEnabled.inventory = inventory
    isEnabled.collect = collect
    isEnabled.subtract = subtract
    return isEnabled, collect, subtract


def install():
    _module('BigWorld', callback=lambda delay, fn: STATE.call('callback', delay, fn),
            player=lambda: Bag(nyTamagotchiRaid=Bag()))
    dependency = _module('helpers.dependency', instance=lambda key: _instance(key))
    helpers = _module('helpers')
    helpers.dependency = dependency
    sys.modules['helpers.dependency'] = dependency
    time_utils = _module('helpers.time_utils')
    time_utils.getServerUTCTime = lambda: getattr(STATE, 'serverTime', 1800000000)

    _module('skeletons')
    _module('skeletons.gui')
    shared = _module('skeletons.gui.shared')
    shared.IItemsCache = 'IItemsCache'
    skeletons = sys.modules['skeletons']
    skeletons.gui = sys.modules['skeletons.gui']
    skeletons.gui.shared = shared

    festivity = _module('skeletons.festivity_factory')
    festivity.IFestivityFactory = 'IFestivityFactory'

    _module('new_year')
    _module('new_year.skeletons')
    ny_skeletons = _module('new_year.skeletons.new_year')
    ny_skeletons.INewYearTamagotchiController = 'INewYearTamagotchiController'
    ny_skeletons.ITamagotchiDataProvider = 'ITamagotchiDataProvider'
    ny_skeletons.ITamagotchiWebRequester = 'ITamagotchiWebRequester'
    sys.modules['new_year'].skeletons = sys.modules['new_year.skeletons']
    sys.modules['new_year.skeletons'].new_year = ny_skeletons

    _module('new_year_common')
    _module('new_year_common.items')
    _module('new_year_common.items.components')
    ny_consts = _module('new_year_common.items.components.ny_constants')

    class RaidState(object):
        ACTIVE = 0
        FINISHED = 1
        NOT_ACTIVE = 2

    ny_consts.RaidState = RaidState
    ny_consts.ENT_TAMAGOCHI = 'ny_racoon_unlock'

    _module('new_year.helpers')
    server_settings = _module('new_year.helpers.server_settings')
    server_settings.getNewYearServerSettings = lambda: Bag(
        get=lambda name, default=None: ({'components': STATE.components}
                                        if name == 'raid_config' else default))
    isEnabled, collect, subtract = makeHelpers()
    ny_helpers = _module('new_year.helpers.ny_helpers')
    ny_helpers.collectRaidReservedResources = collect
    ny_helpers.isRaidComponentEnabled = isEnabled
    ny_helpers.subtractRaidReservedResources = subtract
    sys.modules['new_year'].helpers = sys.modules['new_year.helpers']

    itemsCache = Bag(isSynced=lambda: STATE.synced)

    def _instance(key):
        if key == 'IItemsCache':
            return itemsCache
        if key == 'IFestivityFactory':
            return makeFactory()
        if key == 'INewYearTamagotchiController':
            return makeController()
        if key == 'ITamagotchiDataProvider':
            return makeProvider()
        if key == 'ITamagotchiWebRequester':
            return makeWebRequester()
        raise KeyError(key)

    return Bag(RaidState=RaidState, inventory=isEnabled.inventory,
               state=STATE)