# -*- coding: utf-8 -*-
"""NY pet raid helper.

Garage-only automation for the New Year raccoon:
  * receives a finished raid reward,
  * feeds the pet through the client gateway while its needs are below the
    raid threshold,
  * repeats the player's own last raid (recipePolicy=repeat; the automatic
    receipt picker is opt-in through recipePolicy=preset),
  * optionally burns raid boosts to shorten an active raid.

Every server call is the same one the vanilla UI performs, on the player's own
session: AccountCommands 20183/20184/20185 and the clientgw requesters.
"""
import math
import os
import re
import time
import traceback

import BigWorld
from helpers import dependency

_MOD_DIR_NAME = 'ny.petraid'
# Base of the settings-page version: ModsSettingsAPI replaces a stored page
# only when this number grows, so the pushed value adds the current timestamp.
_TEMPLATE_VERSION = 9
# Config schema version: an untouched config.json written by an older build is
# upgraded on load (see _migrateConfig).
_CFG_VERSION = 2
_CFG_REL = os.path.join('mods', 'configs', _MOD_DIR_NAME, 'config.json')
_LOG_NAME = 'raccoon.log'
_LOG_LIMIT = 2 * 1024 * 1024

_DEFAULTS = {
    'configVersion': _CFG_VERSION,
    'enabled': True,
    'tick': 60,
    'feed': True,
    'receiveReward': True,
    'speedup': True,
    'autoExchange': False,  # 1000 mandarins for one coin
    'autoSpin': False,      # use all available machine coins
    'speedupBurst': 5,
    # repeat = resend the player's own last raid; preset = auto-pick a receipt
    'recipePolicy': 'repeat',
    'sendRaid': True,
    'repeatCount': 0,
    'allowMixedRecipes': True,
    'priorityReceipts': [],
    'fragmentTokens': [],
    'fixedSlots': [],
    'replaySlots': [],
    'allowGold': 0,
    'maxGoldPerRaid': 0,
    'feedTargetState': 3,
    'feedReserve': 0,
    'feedToRaidPoint': 'auto',
    'buyMissingFeed': True,
    'maxGoldPerFeed': 0,
    'commandCooldown': 45,
    'feedCooldown': 90,
    'logFile': True,
    'dumpRaidData': True,
    'verbose': False,
}

# errorStr -> extra cooldown in seconds
_ERROR_BACKOFF = {
    'Already active': 120,
    'Has unreceived reward': 30,
    'Not finished': 120,
    'Daily limit reached': 1800,
    'Not enough resources': 900,
    'No boosts': 300,
    'Tamagotchi is not unlocked': 3600,
    'Entity not alive': 60,
    'Service validation error': 600,
    'Not enough gold': 900,
}


def _game_root():
    root = os.getcwd()
    if os.path.isdir(os.path.join(root, 'res', 'packages')):
        return root
    here = os.path.abspath(os.path.dirname(__file__))
    while here and here != os.path.dirname(here):
        if os.path.isfile(os.path.join(here, 'Tanki.exe')):
            return here
        here = os.path.dirname(here)
    return os.getcwd()


def _client_version(root):
    """Client patch version: paths.xml points at ./mods/<version>."""
    try:
        fh = open(os.path.join(root, 'paths.xml'), 'r')
        try:
            text = fh.read()
        finally:
            fh.close()
    except Exception:
        return None
    match = re.search(r'\./mods/(\d+\.\d+\.\d+\.\d+)', text)
    return match.group(1) if match else None


def _version_dir(root):
    """mods/<version> the client loads from; falls back to the biggest one."""
    mods = os.path.join(root, 'mods')
    version = _client_version(root)
    if version:
        candidate = os.path.join(mods, version)
        if os.path.isdir(candidate):
            return candidate
    try:
        names = [n for n in os.listdir(mods)
                 if n.count('.') == 3 and n.replace('.', '').isdigit()]
    except Exception:
        return 'mods'
    if not names:
        return 'mods'

    def weight(name):
        try:
            count = len([f for f in os.listdir(os.path.join(mods, name))
                         if f.lower().endswith('.mtmod')])
        except Exception:
            count = 0
        return (count, [int(x) for x in name.split('.')])

    names.sort(key=weight)
    return os.path.join(mods, names[-1])


class _Log(object):

    def __init__(self, cfg):
        self._fh = None
        self._path = None
        self._verbose = bool(cfg.get('verbose'))
        self._open(cfg)

    def _open(self, cfg):
        if not cfg.get('logFile'):
            return
        root = _game_root()
        candidates = []
        try:
            candidates.append(os.path.join(_version_dir(root), _MOD_DIR_NAME))
        except Exception:
            pass
        candidates.append(os.path.join('mods', 'configs', _MOD_DIR_NAME))
        candidates.append(root)
        for folder in candidates:
            try:
                if not os.path.isdir(folder):
                    os.makedirs(folder)
                path = os.path.join(folder, _LOG_NAME)
                if os.path.isfile(path) and os.path.getsize(path) > _LOG_LIMIT:
                    os.remove(path)
                self._fh = open(path, 'ab')
                self._path = os.path.abspath(path)
                break
            except Exception:
                continue
        if self._fh is not None:
            self.note('--- log opened: %s', self._path)

    @property
    def path(self):
        return self._path

    def note(self, msg, *args):
        if self._fh is None:
            return
        try:
            text = msg % args if args else msg
            if isinstance(text, unicode):
                text = text.encode('utf-8')
            self._fh.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), text))
            self._fh.flush()
        except Exception:
            pass

    def debug(self, msg, *args):
        if self._verbose:
            self.note(msg, *args)


class _AutoRaid(object):

    def __init__(self):
        self._cfg = dict(_DEFAULTS)
        self._log = None
        self._tickID = None
        self._machineJob = None
        self._machineRetry = 0
        self._requestToken = None
        self._waitUntil = 0.0
        self._pending = None
        self._pendingSince = 0.0
        self._burstLeft = 0
        self._warned = set()
        self._lastPetSig = None
        self._dumped = False
        self._lastStart = None
        self._lastState = None
        self._replay = None
        self._cfgMtime = None
        self._lastRepeatCount = None
        self._lastInfoRequest = 0.0
        self._lastSkipNote = 0.0
        self._migrated = False

    # ---- lifecycle -----------------------------------------------------

    def start(self):
        self._cfg = self._loadConfig()
        self._log = _Log(self._cfg)
        self._log.note('ny.petraid %s started, config keys: %s',
                       '1.1.3', ', '.join(sorted(self._cfg.keys())))
        if getattr(self, '_loadError', None):
            self._log.note('config.json not applied, defaults in use:\n%s',
                           self._loadError)
        if self._migrated:
            self._log.note('config migrated to v%s: recipePolicy=%s',
                           _CFG_VERSION, self._cfg.get('recipePolicy'))
        try:
            self._log.note('paths: root=%s log=%s replay=%s config=%s',
                           _game_root(), self._log.path, self._replayPath(),
                           self._configPath())
        except Exception:
            pass
        try:
            self._log.note('config: %s',
                           dict((key, self._cfg.get(key)) for key in sorted(self._cfg)))
        except Exception:
            pass
        self._loadReplay()
        self._panel = _Panel(self)
        self._modsList = _ModsListEntry(self)
        BigWorld.callback(40.0, self._panel.tryRegister)
        self._schedule(25.0)
        BigWorld.callback(26.0, self._machineTick)

    def _configPath(self):
        return os.path.join(_game_root(), _CFG_REL)

    def _loadConfig(self):
        cfg = dict(_DEFAULTS)
        path = self._configPath()
        try:
            if not os.path.isdir(os.path.dirname(path)):
                os.makedirs(os.path.dirname(path))
            if not os.path.isfile(path):
                raw = '{\n' + ',\n'.join('  "%s": %s' % (k, _jsonValue(v))
                                        for k, v in sorted(_DEFAULTS.items())) + '\n}\n'
                fh = open(path, 'w')
                try:
                    fh.write(raw)
                finally:
                    fh.close()
        except Exception:
            pass
        loaded = None
        try:
            import json
            fh = open(path, 'r')
            try:
                loaded = json.load(fh)
            finally:
                fh.close()
            if isinstance(loaded, dict):
                cfg.update(loaded)
            else:
                loaded = None
        except Exception:
            self._loadError = traceback.format_exc()
        if self._migrateConfig(cfg, loaded):
            self._saveConfig(cfg)
            self._migrated = True
        try:
            self._cfgMtime = os.path.getmtime(path)
        except Exception:
            self._cfgMtime = None
        return cfg

    def _migrateConfig(self, cfg, loaded):
        """Upgrade a config.json written by an older build.

        Builds up to 1.1.1 wrote the auto-picker default ("preset") into
        config.json on the first launch.  That default never repeats the
        player's own raid, so an untouched file is switched to "repeat".
        Returns True while the stored schema version is behind.
        """
        if not isinstance(loaded, dict):
            return False
        try:
            version = int(loaded.get('configVersion', 1) or 1)
        except (TypeError, ValueError):
            version = 1
        if version >= _CFG_VERSION:
            return False
        if cfg.get('recipePolicy') == 'preset' \
                and not (cfg.get('priorityReceipts')
                         or cfg.get('fixedSlots')
                         or cfg.get('replaySlots')):
            cfg['recipePolicy'] = 'repeat'
        cfg['configVersion'] = _CFG_VERSION
        return True

    def _saveConfig(self, cfg):
        try:
            import json
            path = self._configPath()
            folder = os.path.dirname(path)
            if not os.path.isdir(folder):
                os.makedirs(folder)
            text = json.dumps(cfg, ensure_ascii=True, indent=2, sort_keys=True)
            tmp = path + '.tmp'
            fh = open(tmp, 'wb')
            try:
                fh.write(text)
            finally:
                fh.close()
            if os.path.isfile(path):
                os.remove(path)
            os.rename(tmp, path)
            try:
                self._cfgMtime = os.path.getmtime(path)
            except Exception:
                self._cfgMtime = None
        except Exception:
            if self._log is not None:
                self._log.note('config save failed:\n%s', traceback.format_exc())

    def _maybeReloadConfig(self):
        """Pick up in-game UI changes without restarting the client."""
        path = self._configPath()
        try:
            mtime = os.path.getmtime(path)
        except Exception:
            return
        if self._cfgMtime is None:
            self._cfgMtime = mtime
            return
        if mtime == self._cfgMtime:
            return
        self._cfgMtime = mtime
        try:
            import json
            fh = open(path, 'r')
            try:
                loaded = json.load(fh)
            finally:
                fh.close()
        except Exception:
            self._log.note('config reload failed:\n%s', traceback.format_exc())
            return
        old = self._cfg
        cfg = dict(_DEFAULTS)
        if isinstance(loaded, dict):
            cfg.update(loaded)
        if self._migrateConfig(cfg, loaded if isinstance(loaded, dict) else None):
            self._saveConfig(cfg)
        self._cfg = cfg
        changed = [key for key in sorted(set(cfg) | set(old))
                   if cfg.get(key) != old.get(key)]
        if changed:
            self._log.note('config reloaded, changed: %s', ', '.join(changed))

    def _schedule(self, delay):
        self._tickID = BigWorld.callback(delay, self._tick)

    def _tick(self):
        self._tickID = None
        try:
            self._maybeReloadConfig()
            self._step()
            self._modsList.update()
        except Exception:
            self._log.note('EXCEPTION in step:\n%s', traceback.format_exc())
        try:
            delay = max(15, int(self._cfg.get('tick', 60)))
        except Exception:
            delay = 60
        self._schedule(delay)

    # The garage and the machine view share the same event currency cache.
    # Keep one timer, independent of raid cooldowns and the sendRaid switch.
    def _machineTick(self):
        try:
            self._maybeReloadConfig()
            self._machineStep()
        except Exception:
            self._machineRetry = time.time() + 300
            self._log.note('machine: local failure, pause 300s:\n%s', traceback.format_exc())
        finally:
            BigWorld.callback(3.0, self._machineTick)

    def _machineStep(self):
        now = time.time()
        if now < self._machineRetry or self._pending:
            return
        if not any(_Panel._asBool(self._cfg.get(key)) for key in ('autoExchange', 'autoSpin')):
            return
        player = BigWorld.player()
        if player is None or not hasattr(player, 'nyTamagotchiRaid'):
            return
        from skeletons.gui.shared import IItemsCache
        cache = dependency.instance(IItemsCache)
        if not cache.isSynced():
            return
        from new_year.helpers.server_settings import getNewYearMachineConfig
        from new_year.skeletons.new_year import INewYearCurrencyController, INewYearSurpriseMachine
        from new_year.gui.shared.ny_machine_helper import getMachineLootboxToken
        config = getNewYearMachineConfig()
        if not config or not config.isEnabled():
            return
        machine = dependency.instance(INewYearSurpriseMachine)
        if machine.isMachineBusy or machine.isMachineActivated:
            return
        currency = dependency.instance(INewYearCurrencyController)
        fruit, coins = currency.getMandarinTokenCount, currency.getGiftMachineTokenCount
        token = getMachineLootboxToken()
        if not token or fruit is None or coins is None or fruit < 0 or coins < 0:
            return
        if self._machineJob:
            job = self._machineJob
            if job['token'] != token:
                return
            if not job['ack']:
                if now - job['sent'] > 180 and not job.get('warned'):
                    job['warned'] = True
                    self._log.note('machine: no reply, paused until confirmation or restart')
                return
            # A successful reply can precede the inventory update by several ticks.
            if job['op'] == 'exchange':
                if coins <= job['coins'] or fruit > job['fruit'] - 1000:
                    return
            elif coins == job['coins'] and not job.get('refund'):
                return
            self._machineJob = None
            self._log.note('machine: synced mandarins=%s coins=%s', fruit, coins)
        if not coins and fruit < 1000:
            return
        # Re-read the switches immediately before spending. A missing or broken
        # config must never opt the player in.
        import json
        with open(self._configPath(), 'r') as fh:
            disk = json.load(fh)
        if not _Panel._asBool(disk.get('enabled', True)):
            return
        if coins and _Panel._asBool(disk.get('autoSpin')):
            from gui.shared.gui_items.processors.loot_boxes import LootBoxOpenProcessor
            from lootboxes_common import makeLootboxID
            box = cache.items.tokens.getLootBoxByID(makeLootboxID(token))
            if box is None:
                return
            op, processor = 'spin', LootBoxOpenProcessor(box, 1)
        elif fruit >= 1000 and _Panel._asBool(disk.get('autoExchange')):
            if not machine.canBuyCoin or config.getCoinPrice() != 1000:
                self._skip('machine: exchange locked or price differs from 1000')
                return
            from new_year.gui.shared.gui_items.processors.ny_processor import BuyMachineCoinsProcessor
            op, processor = 'exchange', BuyMachineCoinsProcessor(1)
        else:
            return
        from adisp import adisp_process
        job = dict(op=op, fruit=fruit, coins=coins, sent=now, token=token, ack=False)
        self._machineJob = job
        self._log.note('machine: %s mandarins=%s coins=%s', op, fruit, coins)

        @adisp_process
        def request():
            try:
                result = yield processor.request()
            except Exception:
                self._machineFailed(job, traceback.format_exc())
                return
            if self._machineJob is not job:
                return
            if not result or not result.success:
                self._machineFailed(job, _short(result))
                return
            job['ack'] = True
            data = getattr(result, 'auxData', None) or {}
            rewards = data.get('bonus', []) if isinstance(data, dict) else []
            self._log.note('machine: %s ok bonus=%s', op, _short(rewards, 2000))
            # A reward of the same coin can leave the balance unchanged.
            if op == 'spin':
                for bonus in rewards or []:
                    if isinstance(bonus, dict):
                        award = (bonus.get('tokens') or {}).get(token)
                        if isinstance(award, dict) and award.get('count', 0) > 0:
                            job['refund'] = True
        try:
            request()
        except Exception:
            self._machineFailed(job, traceback.format_exc())

    def _machineFailed(self, job, reason):
        if self._machineJob is job and not job['ack']:
            self._machineJob = None
            self._machineRetry = time.time() + 300
            self._log.note('machine: %s failed, pause 300s: %s', job['op'], reason)

    def _safeStep(self):
        try:
            self._step()
        except Exception:
            self._log.note('EXCEPTION in step:\n%s', traceback.format_exc())

    def _intCfg(self, key, default, minimum=5):
        try:
            value = int(self._cfg.get(key, default) or default)
        except Exception:
            value = default
        return max(minimum, value)

    # ---- one decision per tick ----------------------------------------

    def _step(self):
        cfg = self._cfg
        if not cfg.get('enabled', True):
            self._log.debug('step: mod disabled by config')
            return
        self._feedBatchDeadline = 0
        if self._pending:
            if time.time() - self._pendingSince > 180:
                self._log.note('pending %s timed out, clearing', self._pending)
                self._requestToken = None
                self._pending = None
                self._pendingSince = 0.0
            else:
                self._log.debug('step: waiting for pending %s (%.0fs)',
                                self._pending, time.time() - self._pendingSince)
                return
        now = time.time()
        if now < self._waitUntil:
            self._log.debug('step: cooldown %.0fs left', self._waitUntil - now)
            return
        player = BigWorld.player()
        if player is None or not hasattr(player, 'nyTamagotchiRaid'):
            self._log.debug('step: garage player is not ready yet')
            return
        try:
            from skeletons.gui.shared import IItemsCache
            if not dependency.instance(IItemsCache).isSynced():
                self._log.debug('step: items cache is not synced yet')
                return
        except Exception:
            self._log.debug('step: items cache unavailable')
            return
        try:
            from skeletons.festivity_factory import IFestivityFactory
            factory = dependency.instance(IFestivityFactory)
            if factory is None or factory.getRaidRequester() is None:
                return
            processor = factory.getProcessor()
            if not hasattr(processor, 'startTamagotchiRaid'):
                self._log.debug('step: processor has no startTamagotchiRaid')
                return
        except Exception:
            self._log.debug('step: festivity factory unavailable')
            return
        try:
            from new_year.skeletons.new_year import (INewYearTamagotchiController,
                                                    ITamagotchiDataProvider)
            from new_year_common.items.components.ny_constants import RaidState
            controller = dependency.instance(INewYearTamagotchiController)
            provider = dependency.instance(ITamagotchiDataProvider)
        except Exception:
            self._log.debug('step: new year controller/provider unavailable')
            return
        state = None
        try:
            state = controller.getRaidState()
        except Exception:
            self._log.debug('step: raid state read failed')
            return
        self._log.debug('step: tick state=%s boost=%s pending=%s',
                        _stateName(RaidState, state),
                        controller.getRaidBoostAmount(), self._pending)
        if state != self._lastState:
            self._log.note('state: %s raid=%s boost=%s',
                           _stateName(RaidState, state),
                           _short(controller.getRaidData()),
                           controller.getRaidBoostAmount())
            self._lastState = state

        if cfg.get('dumpRaidData', True) and not self._dumped:
            self._dumpRaidData(controller, provider)

        if state == RaidState.ACTIVE:
            self._captureReplay(controller)

        if self._maintainPet(cfg, provider):
            return
        if state == RaidState.FINISHED:
            self._onFinished(cfg, processor)
        elif state == RaidState.ACTIVE:
            self._onActive(cfg, controller, processor)
        else:
            self._onIdle(cfg, controller, provider, processor)

    # ---- branches ------------------------------------------------------

    def _maintainPet(self, cfg, provider):
        """Feed the pet regardless of the raid state.

        The pet degrades while the raid is running, so feeding must not wait
        for an idle raid: otherwise a five hour raid leaves it unfed all day.
        """
        if not cfg.get('feed', True):
            return False
        try:
            if not provider.isValidConfig:
                return False
        except Exception:
            return False
        sig = self._petSignature(provider)
        if sig != self._lastPetSig:
            self._lastPetSig = sig
            self._logPetState(provider)
        needs = self._collectNeeds(provider)
        self._log.debug('maintain: needs=%s', [(n[0], n[1]) for n in needs])
        if not needs:
            return False
        # feed every hungry indicator at once: the bonus depends on all three
        for need in needs:
            self._feed(need)
        return True

    def _onFinished(self, cfg, processor):
        self._log.debug('finished branch: receiveReward=%s', cfg.get('receiveReward'))
        if not cfg.get('receiveReward', True):
            self._log.debug('finished branch: receiving is off')
            return
        self._log.note('raid finished -> taking reward')
        self._cmd('receive', processor.receiveTamagotchiRaidReward)

    def _onActive(self, cfg, controller, processor):
        if not cfg.get('speedup', True):
            return
        try:
            boosts = controller.getRaidBoostAmount()
        except Exception:
            return
        self._log.debug('active branch: boosts=%s burstCfg=%s burstLeft=%s',
                        boosts, cfg.get('speedupBurst'), self._burstLeft)
        if boosts <= 0:
            if self._burstLeft:
                self._log.debug('active branch: no boosts left, burst cleared')
            self._burstLeft = 0
            return
        burst = int(cfg.get('speedupBurst', 5) or 0)
        self._burstLeft = min(int(boosts), burst) if burst > 0 else 1
        if self._burstLeft < 1:
            self._burstLeft = 1
        self._log.note('raid active, boosts=%d -> speedup (%d in a row)',
                       boosts, self._burstLeft)
        self._cmd('speedup', processor.useTamagotchiRaidSpeedup)

    def _onIdle(self, cfg, controller, provider, processor):
        try:
            raidData = controller.getRaidData() or {}
            startTime = raidData.get('startTime') or 0
            duration = raidData.get('duration') or 0
            self._log.debug('idle branch: raidData start=%s duration=%s',
                            startTime, duration)
            if startTime and duration:
                from helpers.time_utils import getServerUTCTime
                if startTime + duration > getServerUTCTime() + 5:
                    self._skip('raid data still shows an active raid')
                    return
        except Exception:
            pass
        try:
            valid = provider.isValidConfig
        except Exception:
            valid = False
        if not valid:
            endTime = 0
            try:
                endTime = int(getattr(provider.config, 'endTime', 0) or 0)
            except Exception:
                endTime = 0
            if endTime:
                try:
                    from helpers.time_utils import getServerUTCTime
                    if getServerUTCTime() > endTime + 86400:
                        self._skip('new year window is closed, idling')
                        return
                except Exception:
                    pass
            self._requestInfo()
            return
        if not self._raidReady(provider):
            self._skip('indicators below raidScalePoint (or stats unknown): not starting')
            return
        if not cfg.get('sendRaid', True):
            self._skip('sendRaid is off: feeding and rewards only')
            return
        # the panel writes the config file at once: honour what is on disk even
        # if the in-memory copy is older
        disk = self._loadConfig()
        if not disk.get('sendRaid', True):
            self._skip('sendRaid is off on disk: not sending')
            cfg = disk
            return
        if disk.get('replaySlots') and disk.get('replaySlots') != cfg.get('replaySlots'):
            cfg['replaySlots'] = disk['replaySlots']
        pick = self._pickReceipt(cfg, controller)
        if pick is None:
            self._skip('no affordable receipt')
            return
        slots, receiptId, duration = pick
        self._log.debug('start candidate: receipt=%s slots=%s duration=%s',
                        receiptId, list(slots), duration)
        if receiptId == 'mixed':
            if not cfg.get('allowMixedRecipes', True):
                self._skip('no preset receipt fits and allowMixedRecipes=0')
                return
        elif receiptId == 'fixed' and not self._isPreset(controller, slots) \
                and not cfg.get('allowMixedRecipes', True):
            self._skip('fixed slots are not a preset receipt and allowMixedRecipes=0')
            return
        gold = self._goldCost(self._components(), slots)
        self._log.note('start raid receipt=%s slots=%s duration=%s gold=%s',
                       '(mixed)' if receiptId == 'mixed' else receiptId,
                       list(slots), '%ss' % duration if duration else 'n/a', gold)
        logStr = self._petLog(provider)
        self._lastStart = (receiptId, list(slots), duration)
        self._cmd('start', lambda callback: processor.startTamagotchiRaid(
            list(slots), logStr, callback))

    # ---- pet needs -----------------------------------------------------

    def _collectNeeds(self, provider):
        """[(name, needItems, owned, item, scale)] below the feed target."""
        entries = []
        try:
            config = provider.config
            info = provider.playerInfo
        except Exception:
            return []
        if config is None or info is None:
            return []
        self._raidPoint = getattr(config, 'raidScalePoint', 0) or 0
        targetState = int(self._cfg.get('feedTargetState', 3) or 0)
        indicators = getattr(info, 'indicators', None) or {}
        for name in sorted(getattr(config, 'indicators', {}).keys()):
            try:
                if provider.isIndicatorLocked(name):
                    continue
            except Exception:
                continue
            value = indicators.get(name, -1)
            if value is None or value < 0:
                continue
            indicator = config.indicators[name]
            item = indicator.item
            scale = getattr(item, 'scalePoint', 0) or 0
            if scale <= 0:
                continue
            entries.append((name, value, indicator, item, scale,
                            self._levelPoints(indicator, targetState)))
        if not entries:
            return []
        self._log.note('feed calc: raidPoint=%s targetState=%s target=%s entries=%s',
                       getattr(self, '_raidPoint', 0), targetState,
                       self._cfg.get('feedReserve', 0),
                       [(name, value, levelTarget, self._holdPoint(self._indicator(provider, name), levelTarget, self._maxPoints(provider, name)))
                        for name, value, _, _, _, levelTarget in entries])
        mode = self._cfg.get('feedToRaidPoint', 'auto')
        raidPoint = self._raidPoint
        atLevel = all(value >= target for _, value, _, _, _, target in entries)
        out = []
        for name, value, indicator, item, scale, levelTarget in entries:
            target = levelTarget
            if mode is True or mode == 'true':
                target = max(target, raidPoint)
            elif mode == 'auto' and atLevel and raidPoint and value < raidPoint:
                target = raidPoint
                self._noteAutoTopUp(raidPoint, levelTarget)
            maxPoints = getattr(indicator, 'maxPoints', 0) or 0
            if maxPoints and target > maxPoints:
                target = maxPoints
            hold = self._holdPoint(indicator, target, maxPoints)
            if value >= hold:
                continue
            amount = int(math.ceil(float(hold - value) / scale))
            if amount <= 0:
                continue
            try:
                owned = provider.getIndicatorCurrency(name)
            except Exception:
                owned = 0
            if owned is None or owned < 0:
                owned = 0
            out.append((name, amount, owned, item, scale))
        return out

    def _indicator(self, provider, name):
        try:
            return provider.config.indicators[name]
        except Exception:
            return None

    def _maxPoints(self, provider, name):
        indicator = self._indicator(provider, name)
        return getattr(indicator, 'maxPoints', 0) or 0

    def _stateOf(self, indicator, value):
        try:
            levels = list(getattr(indicator, 'levels', []) or [])
        except Exception:
            return -1
        state = 0
        for index, level in enumerate(levels):
            if value >= (getattr(level, 'points', 0) or 0):
                state = getattr(level, 'state', index)
        return state

    def _holdPoint(self, indicator, target, maxPoints):
        """Value below which feeding starts.

        The level bar in the game is 0..maxPoints split into the level points,
        so sitting just above the level start means the bar is almost empty
        and the pet drops a level on the next tick of degradation.  Feed as
        soon as the reserve above the level start is used up.
        """
        try:
            reserve = int(self._cfg.get('feedReserve', 0) or 0)
        except (TypeError, ValueError):
            reserve = 0
        if not target:
            return 0
        if reserve == 1:
            return target
        if reserve <= 0:
            span = (maxPoints - target) if (maxPoints and maxPoints > target) else 0
            if span > 0:
                reserve = max(1, int(span / 2))
            else:
                reserve = max(1, int(target / 4))
        hold = target + reserve
        if maxPoints and hold > maxPoints:
            hold = maxPoints
        return hold

    def _levelPoints(self, indicator, targetState):
        levels = list(getattr(indicator, 'levels', []) or [])
        if not levels:
            return getattr(self, '_raidPoint', 0) or 0
        index = min(max(targetState, 0), len(levels) - 1)
        level = levels[index]
        if getattr(level, 'state', index) < targetState:
            level = levels[-1]
        return getattr(level, 'points', 0) or 0

    def _noteAutoTopUp(self, raidPoint, levelTarget):
        key = ('auto', raidPoint, levelTarget)
        if key in self._warned:
            return
        self._warned.add(key)
        self._log.note('level target %s is below raid point %s: topping up to the '
                       'raid point so the raid can start (feedToRaidPoint=auto)',
                       levelTarget, raidPoint)

    def _raidReady(self, provider):
        try:
            config = provider.config
            info = provider.playerInfo
            if config is None or info is None:
                return False
            indicators = getattr(config, 'indicators', None) or {}
            if not indicators:
                return False
            threshold = getattr(config, 'raidScalePoint', 0) or 0
            values = getattr(info, 'indicators', None) or {}
            anyUnlocked = False
            for name in indicators:
                if provider.isIndicatorLocked(name):
                    continue
                anyUnlocked = True
                if max(0, values.get(name, -1)) < threshold:
                    return False
            return anyUnlocked
        except Exception:
            return False

    def _feed(self, need):
        name, needItems, owned, item, scale = need
        try:
            from new_year.skeletons.new_year import ITamagotchiWebRequester
            requester = dependency.instance(ITamagotchiWebRequester)
        except Exception:
            return
        itemId = getattr(item, 'id', 0)
        self._log.debug('feed need=%s needItems=%s owned=%s item=%s scale=%s',
                        name, needItems, owned, itemId, scale)
        if owned < needItems and self._cfg.get('buyMissingFeed', True):
            self._buyFeed(name, needItems - owned, item)
            return
        if owned <= 0:
            self._buyFeed(name, needItems, item)
            return
        amount = min(needItems, owned)
        self._log.note('feed %s: item=%s count=%s (have %s, need %s)',
                       name, itemId, amount, owned, needItems)
        deadline = getattr(self, '_feedBatchDeadline', 0) or 0
        if not deadline:
            deadline = time.time() + self._intCfg('feedCooldown', 90)
            self._feedBatchDeadline = deadline
        self._waitUntil = deadline
        try:
            requester.activateItem(itemId, amount)
        except Exception:
            self._log.note('feed failed locally:\n%s', traceback.format_exc())

    def _buyFeed(self, name, count, item):
        cfg = self._cfg
        if not cfg.get('buyMissingFeed', True):
            self._skip('%s: no items and buying is off' % name)
            return
        price = int(getattr(item, 'price', 0) or 0)
        currency = str(getattr(item, 'currency', '') or '')
        cost = price * count
        limit = int(cfg.get('maxGoldPerFeed', 0) or 0)
        if currency.lower() in ('gold', 'golds') and limit > 0 and cost > limit:
            self._skip('%s: %s items cost %s gold > maxGoldPerFeed' % (name, count, cost))
            return
        try:
            from new_year.skeletons.new_year import ITamagotchiWebRequester
            requester = dependency.instance(ITamagotchiWebRequester)
        except Exception:
            return
        self._log.note('buy %s: item=%s count=%s price=%s %s cost=%s',
                       name, getattr(item, 'id', 0), count, price, currency, cost)
        deadline = getattr(self, '_feedBatchDeadline', 0) or 0
        if not deadline:
            deadline = time.time() + self._intCfg('feedCooldown', 90)
            self._feedBatchDeadline = deadline
        self._waitUntil = deadline
        try:
            requester.buyItems({int(getattr(item, 'id', 0)): int(count)})
        except Exception:
            self._log.note('buy failed locally:\n%s', traceback.format_exc())

    # ---- repeat the raid the player already chose ----------------------

    def _replayPath(self):
        folder = os.path.dirname(self._log.path) if (self._log and self._log.path) else None
        if not folder:
            folder = os.path.join(_version_dir(_game_root()), _MOD_DIR_NAME)
        return os.path.join(folder, 'replay.json')

    def _loadReplay(self):
        try:
            import json
            fh = open(self._replayPath(), 'rb')
            try:
                data = json.load(fh)
            finally:
                fh.close()
            slots = [int(x) for x in (data.get('slots') or [])]
            if len(slots) == 3:
                self._replay = {'slots': slots,
                                'receiptId': data.get('receiptId'),
                                'done': int(data.get('done', 0) or 0),
                                'savedAt': data.get('savedAt')}
                self._log.note('replay slots loaded: %s done=%s (saved %s)',
                               slots, self._replay.get('done'), data.get('savedAt'))
        except Exception:
            pass

    def _saveReplay(self, slots, receiptId=None, done=None):
        try:
            import json
            slots = [int(x) for x in slots]
            previous = self._replay or {}
            sameSlots = sorted(previous.get('slots') or []) == sorted(slots)
            if done is None:
                done = (previous.get('done', 0) or 0) if sameSlots else 0
            if receiptId is None and sameSlots:
                receiptId = previous.get('receiptId')
            data = {'slots': slots,
                    'receiptId': receiptId,
                    'done': int(done),
                    'savedAt': time.strftime('%Y-%m-%d %H:%M:%S')}
            text = json.dumps(data, ensure_ascii=True, indent=2)
            fh = open(self._replayPath(), 'wb')
            try:
                fh.write(text)
            finally:
                fh.close()
            self._replay = data
            self._log.debug('replay saved: slots=%s done=%s receipt=%s',
                            data['slots'], data['done'], data.get('receiptId'))
        except Exception:
            self._log.note('replay save failed:\n%s', traceback.format_exc())

    def _captureReplay(self, controller):
        """Remember the slots of the raid that is running right now."""
        try:
            data = controller.getRaidData() or {}
        except Exception:
            return
        slots = (data.get('componentIDs') or data.get('componentIds')
                 or data.get('slots') or [])
        try:
            slots = [int(x) for x in slots]
        except (TypeError, ValueError):
            return
        if len(slots) != 3:
            return
        try:
            pinned = [int(x) for x in (self._cfg.get('replaySlots') or [])]
        except (TypeError, ValueError):
            pinned = []
        if len(pinned) == 3 and sorted(pinned) != sorted(slots):
            self._log.debug('replay capture: plan %s is pinned, ignoring running raid %s',
                            pinned, slots)
            return
        if self._replay and sorted(self._replay.get('slots') or []) == sorted(slots):
            self._log.debug('replay capture: running slots %s already saved', slots)
            return
        self._saveReplay(slots, data.get('receiptID'))
        self._log.note('replay slots captured from the running raid: %s', slots)

    def _receiptForSlots(self, receipts, slots):
        wanted = sorted(slots)
        for category in ('public', 'secret'):
            for receiptId, data in (receipts.get(category) or {}).items():
                if not isinstance(data, dict):
                    continue
                try:
                    if sorted(int(x) for x in (data.get('slots') or [])) == wanted:
                        return str(receiptId), data
                except (TypeError, ValueError):
                    continue
        return None, None

    def _statsSlots(self, meta, receipts):
        """Slots of the newest recorded raid: its own components, else its receipt."""
        try:
            stats = meta.get('raidStatistics') or {}
            entries = []
            for value in (stats.values() if isinstance(stats, dict) else []):
                if isinstance(value, dict):
                    entries.append((int(value.get('startTime') or 0), value))
            entries.sort(key=lambda item: item[0], reverse=True)
        except Exception:
            return []
        for _, value in entries:
            slots = _statComponents(value)
            if len(slots) == 3:
                return slots
            receiptId = value.get('receiptID')
            if receiptId is None:
                continue
            for category in ('public', 'secret'):
                data = (receipts.get(category) or {}).get(str(receiptId))
                if isinstance(data, dict):
                    try:
                        slots = [int(x) for x in (data.get('slots') or [])]
                    except (TypeError, ValueError):
                        continue
                    if len(slots) == 3:
                        return slots
        return []

    def _replaySlots(self, cfg, meta, receipts):
        """Slots to repeat: config override -> saved raid -> last receipt."""
        try:
            slots = [int(x) for x in (cfg.get('replaySlots') or [])]
        except (TypeError, ValueError):
            slots = []
        if len(slots) == 3:
            return slots, 'config'
        if self._replay and len(self._replay.get('slots') or []) == 3:
            return list(self._replay['slots']), 'saved'
        slots = self._statsSlots(meta, receipts)
        if slots:
            return slots, 'statistics'
        return [], None

    def _repeatPick(self, cfg, meta, receipts, limits, components):
        count = int(cfg.get('repeatCount', 0) or 0)
        if self._lastRepeatCount is None:
            self._lastRepeatCount = count
        elif count != self._lastRepeatCount:
            self._lastRepeatCount = count
            if self._replay:
                self._saveReplay(self._replay.get('slots') or [],
                                 self._replay.get('receiptId'), 0)
                self._log.note('repeat counter reset (repeatCount=%d)', count)
        slots, source = self._replaySlots(cfg, meta, receipts)
        if len(slots) == 3 and self._replay \
                and sorted(self._replay.get('slots') or []) != sorted(slots):
            self._saveReplay(slots, None, 0)
            self._log.note('repeat plan switched to %s, counter reset', slots)
        self._log.debug('repeat: slots=%s source=%s done=%s count=%s',
                        slots, source, (self._replay or {}).get('done'),
                        cfg.get('repeatCount'))
        if len(slots) != 3:
            self._skip('repeat mode: no slots known yet — start one raid in the '
                       'game manually once; the mod will send the same three '
                       'every time after that')
            return None
        if not all(s in components for s in slots):
            self._skip('repeat slots %s reference unknown components' % (slots,))
            return None
        receiptId, data = self._receiptForSlots(receipts, slots)
        if data is not None:
            if data.get('hidden') or data.get('disabled'):
                self._skip('repeat slots %s match a hidden/disabled receipt %s'
                           % (slots, receiptId))
                return None
            limit = data.get('limit')
            used = limits.get(receiptId, 0) or 0
            if not used:
                try:
                    used = limits.get(int(receiptId), 0) or 0
                except (TypeError, ValueError):
                    used = 0
            if limit is not None and used >= limit:
                self._skip('repeat slots %s: receipt %s hit its limit %s/%s'
                           % (slots, receiptId, used, limit))
                return None
        if not self._fitsResources(components, slots):
            self._skip('repeat slots %s are not affordable right now' % (slots,))
            return None
        if not self._goldAllowed(cfg, components, slots):
            self._skip('repeat slots %s need %s gold but allowGold=0: tick '
                       '"Разрешать тратить золото на поход" in the mod settings'
                       % (slots, self._goldCost(components, slots)))
            return None
        done = int((self._replay or {}).get('done', 0) or 0)
        if count > 0 and done >= count:
            now = time.time()
            if now - getattr(self, '_planNotifiedAt', 0.0) > 21600:
                self._planNotifiedAt = now
                self._notify(u'вРотЕнот: план выполнен (%d/%d), новые походы '
                             u'не отправляю' % (done, count))
            self._skip('repeat plan is finished (%d/%d), not starting' % (done, count))
            return None
        duration = _firstDuration(data) if data is not None else 0
        self._log.note('repeat slots %s (from %s, receipt=%s, duration=%ss, '
                       'progress %d/%s)', slots, source, receiptId or 'handmade',
                       duration, done, count or 'inf')
        return (list(slots), 'repeat', duration)

    # ---- receipt choice ------------------------------------------------

    def _pickReceipt(self, cfg, controller):
        try:
            meta = controller.getRaidMetaData() or {}
            receipts = meta.get('disclosedReceipts') or {}
            limits = meta.get('receiptLimits') or {}
        except Exception:
            return None
        components = self._components()
        if not components:
            self._skip('no components in server settings')
            return None
        policy = cfg.get('recipePolicy', 'preset')
        try:
            self._log.debug('pick: policy=%s public=%d secret=%d limits=%s components=%d',
                            policy, len(receipts.get('public') or {}),
                            len(receipts.get('secret') or {}), limits, len(components))
        except Exception:
            pass
        if policy == 'repeat':
            return self._repeatPick(cfg, meta, receipts, limits, components)
        if policy == 'fixed':
            try:
                slots = [int(x) for x in (cfg.get('fixedSlots') or [])]
            except (TypeError, ValueError):
                slots = []
            if len(slots) != 3:
                self._skip('fixedSlots must hold 3 component ids')
                return None
            if not self._fitsResources(components, slots):
                self._skip('fixed receipt is not affordable right now')
                return None
            if not self._goldAllowed(cfg, components, slots):
                self._skip('fixed receipt needs gold but allowGold=0')
                return None
            return (slots, 'fixed', self._durationFor(receipts, slots))

        pick = self._pickPriority(cfg, receipts, limits, components,
                                  cfg.get('priorityReceipts') or [])
        if pick is not None:
            return pick

        candidates = []
        for category in ('public', 'secret'):
            for receiptId, data in (receipts.get(category) or {}).items():
                if not isinstance(data, dict):
                    continue
                if data.get('hidden') or data.get('disabled'):
                    continue
                try:
                    slots = [int(x) for x in (data.get('slots') or [])]
                except (TypeError, ValueError):
                    continue
                if len(slots) != 3:
                    continue
                limit = data.get('limit')
                if limit is not None and limits.get(receiptId, 0) >= limit:
                    continue
                if not all(s in components for s in slots):
                    continue
                if not self._fitsResources(components, slots):
                    continue
                if not self._goldAllowed(cfg, components, slots):
                    continue
                duration = _firstDuration(data)
                if duration <= 0:
                    continue
                weight = data.get('weight', 0.0) or 0.0
                tier = self._receiptTier(components, slots) if policy in ('fragments',
                                                                         'preset') else 0
                candidates.append((tier, -duration, -weight, str(receiptId),
                                   slots, duration))
        if not candidates:
            if cfg.get('allowMixedRecipes', True):
                mixed = self._mixedSlots(cfg, components)
                if mixed:
                    self._log.note('no preset receipt fits, mixing free slots %s',
                                   mixed)
                    return (mixed, 'mixed', 0)
            return None
        candidates.sort(key=lambda item: item[:4])
        _, _, _, receiptId, slots, duration = candidates[0]
        return (slots, receiptId, duration)

    def _pickPriority(self, cfg, receipts, limits, components, priority):
        """Try the configured receipt ids in order, before any automatic sorting."""
        if not priority:
            return None
        index = {}
        for category in ('public', 'secret'):
            for receiptId, data in (receipts.get(category) or {}).items():
                if isinstance(data, dict):
                    index[str(receiptId)] = data
        for wanted in priority:
            data = index.get(str(wanted))
            if data is None:
                self._skip('priority receipt %s is not in the receipt list' % (wanted,))
                continue
            if data.get('hidden') or data.get('disabled'):
                self._skip('priority receipt %s is hidden or disabled' % (wanted,))
                continue
            try:
                slots = [int(x) for x in (data.get('slots') or [])]
            except (TypeError, ValueError):
                continue
            if len(slots) != 3:
                continue
            limit = data.get('limit')
            used = limits.get(str(wanted), limits.get(wanted, 0)) or 0
            if limit is not None and used >= limit:
                self._skip('priority receipt %s hit its limit %s/%s' % (wanted, used, limit))
                continue
            if not all(s in components for s in slots):
                self._skip('priority receipt %s needs an unknown component' % (wanted,))
                continue
            if not self._fitsResources(components, slots):
                self._skip('priority receipt %s is not affordable right now' % (wanted,))
                continue
            if not self._goldAllowed(cfg, components, slots):
                self._skip('priority receipt %s needs gold, allowGold=0' % (wanted,))
                continue
            duration = _firstDuration(data)
            self._log.note('priority receipt %s chosen (slots=%s duration=%ss)',
                           wanted, slots, duration)
            return (slots, str(wanted), duration)
        return None

    def _mixedSlots(self, cfg, components):
        """Three affordable component ids to hand-mix, cheapest tier first."""
        try:
            from itertools import combinations
        except Exception:
            return None
        tiers = {}
        for componentId, data in (components or {}).items():
            try:
                cid = int(componentId)
            except (TypeError, ValueError):
                continue
            bonus = (data or {}).get('bonus', data) or {}
            tiers[cid] = self._componentTier(bonus)
        if not tiers:
            return None
        ordered = sorted(tiers.keys(), key=lambda cid: (tiers[cid], cid))
        for triple in combinations(ordered, 3):
            slots = list(triple)
            if (self._fitsResources(components, slots)
                    and self._goldAllowed(cfg, components, slots)):
                return slots
        for pair in combinations(ordered, 2):
            for cid in ordered:
                slots = [pair[0], pair[1], cid]
                if (self._fitsResources(components, slots)
                        and self._goldAllowed(cfg, components, slots)):
                    return slots
        return None

    def _isPreset(self, controller, slots):
        """True only if these three slots are an existing receipt, not a hand-made mix."""
        try:
            receipts = (controller.getRaidMetaData() or {}).get('disclosedReceipts') or {}
        except Exception:
            return False
        try:
            wanted = sorted(int(x) for x in slots)
        except (TypeError, ValueError):
            return False
        for category in ('public', 'secret'):
            for _, data in (receipts.get(category) or {}).items():
                if not isinstance(data, dict):
                    continue
                try:
                    if sorted(int(x) for x in (data.get('slots') or [])) == wanted:
                        return True
                except (TypeError, ValueError):
                    continue
        return False

    def _components(self):
        try:
            from new_year.helpers.server_settings import getNewYearServerSettings
            raidConfig = getNewYearServerSettings().get('raid_config', {}) or {}
            return raidConfig.get('components', {}) or {}
        except Exception:
            return {}

    def _fitsResources(self, components, slots):
        try:
            from new_year.helpers.ny_helpers import (collectRaidReservedResources,
                                                     isRaidComponentEnabled,
                                                     subtractRaidReservedResources)
        except Exception:
            return False
        reserved = collectRaidReservedResources(components, slots)
        for componentId in slots:
            data = components.get(componentId)
            if data is None:
                return False
            bonus = data.get('bonus', data)
            available = dict(reserved)
            subtractRaidReservedResources(available, bonus)
            try:
                if not isRaidComponentEnabled(bonus, reservedResources=available):
                    return False
            except Exception:
                return False
        return True

    def _goldCost(self, components, slots):
        total = 0
        for componentId in slots:
            data = components.get(componentId) or {}
            bonus = data.get('bonus', data) or {}
            try:
                total += int(bonus.get('gold', 0) or 0)
            except Exception:
                return None
        return total

    def _goldAllowed(self, cfg, components, slots):
        cost = self._goldCost(components, slots)
        if cost is None:
            return False
        if cost <= 0:
            return True
        if int(cfg.get('allowGold', 0) or 0) <= 0:
            return False
        limit = int(cfg.get('maxGoldPerRaid', 0) or 0)
        return limit <= 0 or cost <= limit

    def _componentTier(self, bonus):
        tokens = bonus.get('tokens') or {}
        for key in tokens:
            low = str(key).lower()
            if 'fragment' in low or 'shard' in low or 'lootbox' in low:
                return 0
        for extra in (self._cfg.get('fragmentTokens') or []):
            if extra in tokens:
                return 0
        for itemIntCD in (bonus.get('items') or {}):
            if self._looksLikeFragmentItem(itemIntCD):
                return 0
        if 'gold' in bonus:
            return 2
        return 1

    def _looksLikeFragmentItem(self, itemIntCD):
        try:
            from skeletons.gui.shared import IItemsCache
            item = dependency.instance(IItemsCache).items.getItemByCD(itemIntCD)
            if item is None:
                return False
            text = '%s %s' % (getattr(item, 'userString', '') or '',
                              getattr(item, 'name', '') or '')
            text = text.lower()
            return ('фраг' in text or 'fragment' in text or 'оскол' in text
                    or 'shard' in text)
        except Exception:
            return False

    def _receiptTier(self, components, slots):
        tiers = []
        for componentId in slots:
            data = components.get(componentId) or {}
            bonus = data.get('bonus', data) or {}
            tiers.append(self._componentTier(bonus))
        if 0 in tiers:
            return 0
        if 2 in tiers:
            return 2
        return 1

    def _durationFor(self, receipts, slots):
        wanted = set(slots)
        for category in ('public', 'secret'):
            for _, data in (receipts.get(category) or {}).items():
                if not isinstance(data, dict):
                    continue
                if set(int(x) for x in (data.get('slots') or [])) == wanted:
                    return _firstDuration(data)
        return 0

    # ---- command plumbing ---------------------------------------------

    def _notify(self, text):
        try:
            from gui import SystemMessages
            SystemMessages.pushMessage(text,
                                       type=SystemMessages.SM_TYPE.Information)
            self._log.debug('notify: %s', text)
        except Exception:
            self._log.debug('notify failed:\n%s', traceback.format_exc())

    def _statusSummary(self):
        parts = []
        try:
            from new_year.skeletons.new_year import INewYearTamagotchiController
            from new_year_common.items.components.ny_constants import RaidState
            controller = dependency.instance(INewYearTamagotchiController)
            state = controller.getRaidState()
            data = controller.getRaidData() or {}
            if state == RaidState.FINISHED:
                parts.append(u'награда ждёт получения')
            elif state == RaidState.ACTIVE and data.get('startTime') \
                    and data.get('duration'):
                left = int(data['startTime']) + int(data['duration']) \
                    - int(time.time())
                if left > 0:
                    parts.append(u'поход %d ч %02d м' % (left // 3600,
                                                         (left % 3600) // 60))
                else:
                    parts.append(u'поход закончился')
            else:
                parts.append(u'похода нет')
        except Exception:
            parts.append(u'нет данных о походе')
        done = int((self._replay or {}).get('done', 0) or 0)
        count = int(self._cfg.get('repeatCount', 0) or 0)
        parts.append(u'сделано %d/%s' % (done, count or u'∞'))
        amount, limit = self._boostInfo()
        if limit:
            parts.append(u'бусты %d/%d' % (amount, limit))
        if not self._cfg.get('enabled', True):
            parts.insert(0, u'мод выключен')
        elif not self._cfg.get('sendRaid', True):
            parts.insert(0, u'отправка выключена')
        return u' · '.join(parts)

    def _statusShort(self):
        amount, limit = self._boostInfo()
        try:
            from new_year.skeletons.new_year import INewYearTamagotchiController
            from new_year_common.items.components.ny_constants import RaidState
            controller = dependency.instance(INewYearTamagotchiController)
            state = controller.getRaidState()
            data = controller.getRaidData() or {}
            if state == RaidState.FINISHED:
                head = u'награда ждёт'
            elif state == RaidState.ACTIVE and data.get('startTime') \
                    and data.get('duration'):
                left = int(data['startTime']) + int(data['duration']) \
                    - int(time.time())
                head = (u'поход %d:%02d' % (left // 3600, (left % 3600) // 60)
                        if left > 0 else u'поход кончился')
            else:
                head = u'похода нет'
        except Exception:
            head = u'нет данных'
        done = int((self._replay or {}).get('done', 0) or 0)
        count = int(self._cfg.get('repeatCount', 0) or 0)
        tail = u'%d/%s' % (done, count or u'∞')
        if limit:
            tail += u' · б %d/%d' % (amount, limit)
        if not self._cfg.get('enabled', True):
            head = u'выкл'
        elif not self._cfg.get('sendRaid', True):
            head = u'без отправки'
        return u'%s · %s' % (head, tail)

    def _boostPath(self):
        folder = os.path.dirname(self._log.path) if self._log.path else None
        if not folder:
            folder = os.path.join(_version_dir(_game_root()), _MOD_DIR_NAME)
        return os.path.join(folder, 'boosts.json')

    def _boostInfo(self):
        """(current, limit) boost counters from the server raid config."""
        try:
            from new_year.helpers.server_settings import getNewYearServerSettings
            config = getNewYearServerSettings().get('raid_config', {}) or {}
            boost = config.get('raidBoost') or {}
            limit = int(boost.get('limit', 0) or 0)
            amount = int(boost.get('amount', 0) or 0)
            try:
                from new_year.skeletons.new_year import INewYearTamagotchiController
                amount = int(dependency.instance(
                    INewYearTamagotchiController).getRaidBoostAmount())
            except Exception:
                pass
            return amount, limit
        except Exception:
            return 0, 0

    def _boostUsedToday(self):
        try:
            import json
            fh = open(self._boostPath(), 'rb')
            try:
                data = json.load(fh)
            finally:
                fh.close()
            if isinstance(data, dict) and data.get('date') == time.strftime('%Y-%m-%d'):
                return int(data.get('used', 0) or 0)
        except Exception:
            pass
        return 0

    def _countBoost(self):
        try:
            import json
            used = self._boostUsedToday() + 1
            path = self._boostPath()
            fh = open(path, 'wb')
            try:
                fh.write(json.dumps({'date': time.strftime('%Y-%m-%d'),
                                     'used': used}, ensure_ascii=True))
            finally:
                fh.close()
            self._log.debug('boosts used today: %d (cap=%s)', used,
                            self._cfg.get('boostPerDay'))
        except Exception:
            self._log.debug('boost counter failed:\n%s', traceback.format_exc())

    def _cmd(self, name, fn):
        self._log.debug('send command: %s (pending=%s)', name, self._pending)
        self._pending = name
        self._pendingSince = time.time()
        try:
            fn(self._makeCallback(name))
        except Exception:
            self._requestToken = None
            self._pending = None
            self._pendingSince = 0.0
            self._waitUntil = time.time() + 300
            self._log.note('%s failed locally:\n%s', name, traceback.format_exc())

    def _makeCallback(self, name):
        token = self._requestToken = object()

        def callback(resultID=None, errorStr='', ext=None):
            if token is not self._requestToken:
                return
            self._requestToken = None
            success = resultID == 0 and not errorStr
            self._pending = None
            self._pendingSince = 0.0
            backoff = self._intCfg('commandCooldown', 45, 1)
            if not success:
                for marker, delay in _ERROR_BACKOFF.items():
                    if marker in (errorStr or ''):
                        backoff = delay
                        break
                self._log.note('%s rejected: result=%s err=%r', name, resultID, errorStr)
            else:
                self._log.note('%s ok: result=%s ext=%s', name, resultID, _short(ext))
                if name == 'receive':
                    self._logReward(ext, resultID)
                    self._notify(u'вРотЕнот: награда получена')
                elif name == 'start':
                    receipt, startedSlots, _ = self._lastStart or (None, None, None)
                    if receipt == 'repeat' and startedSlots:
                        done = int((self._replay or {}).get('done', 0) or 0) + 1
                        self._saveReplay(startedSlots, None, done)
                        self._log.note('repeat progress: %d/%s', done,
                                       self._cfg.get('repeatCount') or 'inf')
                    self._notify(u'вРотЕнот: поход отправлен · %s'
                                 % self._statusSummary())
            self._log.debug('callback %s: backoff %.0fs (error=%r)', name, backoff,
                            errorStr)
            self._waitUntil = time.time() + backoff
            if name == 'speedup' and success:
                self._countBoost()
            if name == 'speedup' and success and self._burstLeft > 1:
                self._burstLeft -= 1
                self._waitUntil = time.time() + 1.5
                self._log.note('speedup queue: %d left', self._burstLeft)
                BigWorld.callback(2.0, self._safeStep)
            else:
                self._burstLeft = 0

        return callback

    def _logReward(self, ext, resultID):
        """Append the real reward payload of a finished raid to raccoon-rewards.jsonl."""
        try:
            import json
            bonus = []
            if isinstance(ext, dict):
                bonus = ext.get('bonus') or []
            receipt, slots, duration = self._lastStart or (None, None, None)
            entry = {'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                     'result': resultID,
                     'receipt': receipt,
                     'slots': slots,
                     'duration': duration,
                     'bonus': bonus}
            folder = os.path.dirname(self._log.path) if self._log.path else os.getcwd()
            path = os.path.join(folder, 'raccoon-rewards.jsonl')
            fh = open(path, 'ab')
            try:
                fh.write(json.dumps(entry, ensure_ascii=True, default=str) + '\n')
            finally:
                fh.close()
            self._log.note('reward logged for receipt=%s slots=%s', receipt, slots)
        except Exception:
            self._log.note('reward log failed:\n%s', traceback.format_exc())

    def _requestInfo(self):
        now = time.time()
        if now - self._lastInfoRequest < 300:
            return
        self._lastInfoRequest = now
        try:
            from new_year.skeletons.new_year import ITamagotchiWebRequester
            dependency.instance(ITamagotchiWebRequester).requestPlayerInfo()
            self._log.note('config missing -> requested player info')
        except Exception:
            pass

    # ---- misc ----------------------------------------------------------

    def _skip(self, reason):
        now = time.time()
        if now - self._lastSkipNote < 600:
            self._log.debug('skip: %s', reason)
            return
        self._lastSkipNote = now
        self._log.note('skip: %s', reason)

    def _petLog(self, provider):
        try:
            info = provider.playerInfo
            indicators = ', '.join('%s=%s' % (k, v)
                                   for k, v in sorted(info.indicators.items()))
            text = 'auto | %s | lastUpdate=%s' % (indicators, info.lastUpdateTime)
        except Exception:
            return 'auto'
        # Account.perform accepts only plain str here (unicode fails the signature check)
        if isinstance(text, unicode):
            text = text.encode('utf-8')
        return str(text)

    def _dumpRaidData(self, controller, provider):
        """Write every raid table the client has to raccoon-dump.json (one shot)."""
        self._dumped = True
        try:
            import json
            data = {'dumpedAt': time.strftime('%Y-%m-%d %H:%M:%S')}
            settings = {}
            try:
                from new_year.helpers.server_settings import getNewYearServerSettings
                ny = getNewYearServerSettings()
                for name in ('raid_config', 'receipts_config',
                             'receipt_components_config'):
                    value = ny.get(name)
                    if value is not None:
                        settings[name] = value
            except Exception:
                self._log.note('dump: server settings unavailable:\n%s',
                               traceback.format_exc())
            data['server_settings'] = settings
            try:
                meta = controller.getRaidMetaData() or {}
                data['raid_meta'] = {'disclosedReceipts': meta.get('disclosedReceipts'),
                                     'receiptLimits': meta.get('receiptLimits'),
                                     'raidStatistics': meta.get('raidStatistics')}
                data['currentRaid'] = controller.getRaidData()
            except Exception:
                pass
            try:
                config = provider.config
                indicators = {}
                for name, indicator in (getattr(config, 'indicators', {}) or {}).items():
                    item = getattr(indicator, 'item', None)
                    indicators[str(name)] = {
                        'maxPoints': getattr(indicator, 'maxPoints', 0),
                        'item': {'id': getattr(item, 'id', 0),
                                 'scalePoint': getattr(item, 'scalePoint', 0),
                                 'price': getattr(item, 'price', 0),
                                 'currency': getattr(item, 'currency', '')},
                        'levels': [{'state': getattr(level, 'state', index),
                                    'points': getattr(level, 'points', 0),
                                    'degradation': getattr(level, 'degradation', 0),
                                    'debPercent': getattr(level, 'debPercent', 0)}
                                   for index, level in enumerate(
                                       getattr(indicator, 'levels', []) or [])]}
                data['pet_config'] = {'raidScalePoint': getattr(config, 'raidScalePoint', 0),
                                      'startTime': getattr(config, 'startTime', 0),
                                      'endTime': getattr(config, 'endTime', 0),
                                      'indicators': indicators}
            except Exception:
                pass
            folder = os.path.dirname(self._log.path) if self._log.path else os.getcwd()
            path = os.path.join(folder, 'raccoon-dump.json')
            text = json.dumps(data, ensure_ascii=True, indent=2, default=str)
            fh = open(path, 'wb')
            try:
                fh.write(text)
            finally:
                fh.close()
            self._log.note('raid dump written: %s (%d bytes)', path, len(text))
        except Exception:
            self._log.note('raid dump failed:\n%s', traceback.format_exc())

    def _petSignature(self, provider):
        try:
            values = provider.playerInfo.indicators or {}
            return tuple((name, values.get(name, -1),
                          bool(provider.isIndicatorLocked(name)))
                         for name in sorted(provider.config.indicators.keys()))
        except Exception:
            return None

    def _logPetState(self, provider):
        try:
            config = provider.config
            targetState = int(self._cfg.get('feedTargetState', 3) or 0)
            parts = []
            for name in sorted(config.indicators.keys()):
                indicator = config.indicators[name]
                value = (provider.playerInfo.indicators or {}).get(name, -1)
                levelPoint = self._levelPoints(indicator, targetState)
                hold = self._holdPoint(indicator, levelPoint,
                                       getattr(indicator, 'maxPoints', 0) or 0)
                parts.append('%s=%s/level%02d=%s/hold=%s/state=%s%s' % (
                    name, value, targetState, levelPoint, hold,
                    self._stateOf(indicator, value),
                    ' locked' if provider.isIndicatorLocked(name) else ''))
            self._log.note('pet: raidPoint=%s; %s',
                           getattr(config, 'raidScalePoint', 0), '; '.join(parts))
        except Exception:
            pass




class _ModsListEntry(object):
    """Row in ModsListAPI; the click opens the mod settings window."""

    _ID = 'ny.petraid'
    _NAME = u'вРотЕнот'
    _ICON = 'gui/maps/icons/modsSettingsApi/icon.png'

    def __init__(self, owner):
        self._owner = owner
        self._added = False
        self._lastText = None

    def _callback(self):
        try:
            import functools
            from gui.modsSettingsApi import g_modsSettingsApi
            from gui.modsSettingsApi.view import loadView
            return functools.partial(loadView, g_modsSettingsApi)
        except Exception:
            return self._clicked

    def _clicked(self, *args):
        try:
            self._owner._notify(u'вРотЕнот: %s' % self._owner._statusSummary())
        except Exception:
            pass

    def update(self, force=False):
        try:
            from gui.modsListApi import g_modsListApi
        except Exception:
            return False
        try:
            text = self._owner._statusShort()
        except Exception:
            return False
        if self._added and text == self._lastText and not force:
            return True
        kwargs = {'id': self._ID, 'name': self._NAME, 'description': text,
                  'icon': self._ICON, 'enabled': True, 'login': True,
                  'lobby': True, 'callback': self._callback()}
        try:
            if not self._added:
                g_modsListApi.addModification(**kwargs)
                self._added = True
                self._owner._log.note('mods list: row added (%s)', text)
            else:
                g_modsListApi.updateModification(**kwargs)
                self._owner._log.debug('mods list: row updated (%s)', text)
            self._lastText = text
        except Exception:
            self._owner._log.note('mods list: row failed:\n%s',
                                  traceback.format_exc())
        return True


class _Panel(object):
    """In-game settings page for ModsSettingsAPI (optional dependency)."""

    _LINKAGE = 'ny.petraid'
    _LOOTBOXES = {'400091': u'Новогодний контейнер',
                  '400092': u'Легендарный контейнер',
                  '400061': u'Контейнер «Арсенал»'}

    def __init__(self, owner):
        self._owner = owner
        self._options = []
        self._baseline = None
        self._applied = {}
        self._registered = False
        self._lastKey = None
        self._lastVersion = 0
        self._openHooked = False

    # ---- config --------------------------------------------------------

    def _readConfig(self):
        cfg = dict(_DEFAULTS)
        loaded = None
        try:
            import json
            fh = open(self._owner._configPath(), 'r')
            try:
                loaded = json.load(fh)
            finally:
                fh.close()
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
        self._owner._migrateConfig(cfg, loaded)
        return cfg

    def _writeConfig(self, cfg):
        try:
            import json
            path = self._owner._configPath()
            folder = os.path.dirname(path)
            if not os.path.isdir(folder):
                os.makedirs(folder)
            text = json.dumps(cfg, ensure_ascii=True, indent=2, sort_keys=True)
            tmp = path + '.tmp'
            fh = open(tmp, 'wb')
            try:
                fh.write(text)
            finally:
                fh.close()
            if os.path.isfile(path):
                os.remove(path)
            os.rename(tmp, path)
            self._owner._log.note('panel: config saved (%s keys)', len(cfg))
        except Exception:
            self._owner._log.note('panel: config save failed:\n%s',
                                  traceback.format_exc())

    # ---- formatting ----------------------------------------------------

    def _componentText(self, componentId):
        try:
            data = (self._owner._components() or {}).get(componentId) \
                or (self._owner._components() or {}).get(str(componentId)) or {}
        except Exception:
            data = {}
        bonus = data.get('bonus', data) or {}
        try:
            if 'gold' in bonus:
                return u'%d голды' % int(bonus['gold'])
            if 'credits' in bonus:
                return _thousands(int(bonus['credits'])) + u' серебра'
            if 'freeXP' in bonus:
                return _thousands(int(bonus['freeXP'])) + u' своб. опыта'
            if 'crystal' in bonus:
                return u'%d бонов' % int(bonus['crystal'])
            for token, value in (bonus.get('tokens') or {}).items():
                box = self._LOOTBOXES.get(str(token).split(':')[-1])
                if box:
                    return u'%s ×%s' % (box, value.get('count', 1))
                return u'%s ×%s' % (token, value.get('count', 1))
            for item, value in (bonus.get('goodies') or {}).items():
                return u'предмет %s ×%s' % (item, value.get('count', 1))
        except Exception:
            pass
        return u'компонент %s' % (componentId,)

    def _bonusText(self, bonus):
        try:
            if not isinstance(bonus, dict):
                return u''
            parts = []
            if 'freeXP' in bonus:
                parts.append(_thousands(int(bonus['freeXP'])) + u' своб. опыта')
            if 'credits' in bonus:
                parts.append(_thousands(int(bonus['credits'])) + u' серебра')
            if 'gold' in bonus:
                parts.append(u'%d голды' % int(bonus['gold']))
            if 'crystal' in bonus:
                parts.append(u'%d бонов' % int(bonus['crystal']))
            for token, value in (bonus.get('tokens') or {}).items():
                box = self._LOOTBOXES.get(str(token).split(':')[-1], str(token))
                parts.append(u'%s ×%s' % (box, value.get('count', 1)))
            for item, value in (bonus.get('items') or {}).items():
                parts.append(u'предмет %s ×%s' % (item, value.get('count', 1)))
            for item, value in (bonus.get('goodies') or {}).items():
                parts.append(u'предмет %s ×%s' % (item, value.get('count', 1)))
            return u' + '.join(parts)
        except Exception:
            return u''

    def _slotsText(self, slots):
        try:
            return u' + '.join(self._componentText(int(item)) for item in slots)
        except Exception:
            return u' + '.join(str(item) for item in (slots or []))

    def _slotShort(self, componentId):
        try:
            data = (self._owner._components() or {}).get(componentId) \
                or (self._owner._components() or {}).get(str(componentId)) or {}
        except Exception:
            data = {}
        bonus = data.get('bonus', data) or {}
        def compact(value):
            value = int(value)
            if value >= 1000 and value % 1000 == 0:
                return u'%dк' % (value // 1000)
            return u'%d' % value
        try:
            if 'gold' in bonus:
                return u'%sг' % compact(bonus['gold'])
            if 'credits' in bonus:
                return u'%s сер' % compact(bonus['credits'])
            if 'freeXP' in bonus:
                return u'%s СО' % compact(bonus['freeXP'])
            if 'crystal' in bonus:
                return u'%s бон' % compact(bonus['crystal'])
            for token in (bonus.get('tokens') or {}):
                box = self._LOOTBOXES.get(str(token).split(':')[-1])
                return u'лутбокс' if box else str(token)
            for item in (bonus.get('goodies') or {}):
                return u'предм.%s' % item
        except Exception:
            pass
        return u'%s' % (componentId,)

    def _slotsShort(self, slots):
        try:
            return u' + '.join(self._slotShort(int(item)) for item in slots)
        except Exception:
            return u''

    def _entryShort(self, when, bonus, duration, slots, current=False):
        stamp = time.strftime('%d.%m %H:%M', time.localtime(when)) if when else u'--'
        tail = self._bonusText(bonus) or self._slotsShort(slots) or u'награда ?'
        hours = u'%d ч' % int(duration // 3600) if duration else u''
        parts = [stamp, u'+' + tail]
        if hours:
            parts.append(hours)
        if current:
            parts.append(u'идёт сейчас')
        return u' · '.join(parts)

    def _entryLabel(self, when, slots, duration, bonus):
        stamp = time.strftime('%d.%m %H:%M', time.localtime(when)) if when else u'--'
        tail = self._bonusText(bonus) or u'?'
        hours = u'%d ч' % int(duration // 3600) if duration else u'?'
        return u'%s · %s · %s · +%s' % (stamp, self._slotsText(slots), hours, tail)

    # ---- history -------------------------------------------------------

    def _rewardsLog(self):
        entries = []
        import json
        try:
            folder = os.path.dirname(self._owner._log.path) \
                if self._owner._log.path else None
            if not folder:
                return entries
            fh = open(os.path.join(folder, 'raccoon-rewards.jsonl'), 'r')
            try:
                lines = fh.readlines()[-40:]
            finally:
                fh.close()
        except Exception:
            return entries
        for line in lines:
            try:
                item = json.loads(line)
            except Exception:
                continue
            slots = item.get('slots') or []
            if len(slots) != 3:
                continue
            when = 0
            try:
                when = int(time.mktime(
                    time.strptime(item.get('at'), '%Y-%m-%d %H:%M:%S')))
            except Exception:
                when = 0
            bonus = item.get('bonus')
            if isinstance(bonus, list) and bonus:
                merged = {}
                for part in bonus:
                    if isinstance(part, dict):
                        merged.update(part.get('bonus') or part)
                bonus = merged
            entries.append({'when': when, 'slots': [int(x) for x in slots],
                            'duration': int(item.get('duration') or 0),
                            'bonus': bonus or {}})
        return entries

    def _statsEntries(self, dump):
        entries = []
        try:
            stats = ((dump.get('raid_meta') or {}).get('raidStatistics') or {})
            receipts = ((dump.get('raid_meta') or {}).get('disclosedReceipts') or {})
            index = {}
            for category in ('public', 'secret'):
                for receiptId, data in (receipts.get(category) or {}).items():
                    if isinstance(data, dict):
                        index[str(receiptId)] = data
            for value in (stats.values() if isinstance(stats, dict) else []):
                if not isinstance(value, dict):
                    continue
                slots = value.get('components')
                if not slots:
                    data = index.get(str(value.get('receiptID')))
                    slots = (data or {}).get('slots')
                if not slots or len(slots) != 3:
                    continue
                duration = 0
                data = index.get(str(value.get('receiptID'))) or {}
                for reward in (data.get('rewards') or []):
                    duration = int((reward or {}).get('duration') or 0)
                    if duration:
                        break
                entries.append({'when': int(value.get('startTime') or 0),
                                'slots': [int(x) for x in slots],
                                'duration': duration,
                                'bonus': value.get('bonus') or {}})
        except Exception:
            pass
        return entries

    def _liveMeta(self):
        """Raid metadata straight from the live controller (no dump needed)."""
        try:
            from new_year.skeletons.new_year import INewYearTamagotchiController
            controller = dependency.instance(INewYearTamagotchiController)
            return controller.getRaidMetaData() or {}
        except Exception:
            return {}

    def _currentRaid(self):
        """The raid that is running right now: the freshest parameters."""
        try:
            from new_year.skeletons.new_year import INewYearTamagotchiController
            controller = dependency.instance(INewYearTamagotchiController)
            data = controller.getRaidData() or {}
            slots = data.get('componentIDs') or []
            if len(slots) != 3:
                return None
            return {'when': int(data.get('startTime') or 0) or int(time.time()),
                    'slots': [int(x) for x in slots],
                    'duration': int(data.get('duration') or 0),
                    'bonus': {}, 'current': True}
        except Exception:
            return None

    def _history(self):
        """Newest first: rewards log entries plus server raid statistics."""
        merged = self._rewardsLog()
        current = self._currentRaid()
        if current:
            merged.append(current)
        meta = self._liveMeta()
        if meta.get('raidStatistics'):
            merged.extend(self._statsEntries({'raid_meta': meta}))
            self._owner._log.debug('panel: live raidStatistics entries=%d',
                                   len(meta.get('raidStatistics') or {}))
        try:
            import json
            folder = os.path.dirname(self._owner._log.path) \
                if self._owner._log.path else None
            fh = open(os.path.join(folder, 'raccoon-dump.json'), 'rb')
            try:
                dump = json.load(fh)
            finally:
                fh.close()
            merged.extend(self._statsEntries(dump))
        except Exception:
            pass
        self._owner._log.debug('panel: history sources=%d entries', len(merged))
        seen = set()
        result = []
        merged.sort(key=lambda item: item.get('when') or 0, reverse=True)
        for item in merged:
            key = (tuple(item['slots']), item.get('when'))
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
            if len(result) >= 10:
                break
        return result

    def _statusText(self):
        try:
            import json
            folder = os.path.dirname(self._owner._log.path) \
                if self._owner._log.path else None
            text = u''
            try:
                raid = {}
                try:
                    from new_year.skeletons.new_year import INewYearTamagotchiController
                    raid = dependency.instance(
                        INewYearTamagotchiController).getRaidData() or {}
                except Exception:
                    raid = {}
                if not raid:
                    fh = open(os.path.join(folder, 'raccoon-dump.json'), 'rb')
                    try:
                        dump = json.load(fh)
                    finally:
                        fh.close()
                    raid = dump.get('currentRaid') or {}
                if raid.get('startTime') and raid.get('duration'):
                    left = int(raid['startTime']) + int(raid['duration']) \
                        - int(time.time())
                    if left > 0:
                        text = u'сейчас идёт, осталось ~%d ч %02d м' % (
                            left // 3600, (left % 3600) // 60)
                    else:
                        text = u'поход завершён, ждёт награды'
            except Exception:
                pass
            done = int((self._owner._replay or {}).get('done', 0) or 0)
            count = int(self._owner._cfg.get('repeatCount', 0) or 0)
            plan = u'%d/%s' % (done, count or u'∞')
            return u'Статус: %s · повторов %s' % (text or u'ожидание', plan)
        except Exception:
            return u'Статус: --'

    def _raidDataReady(self):
        try:
            from new_year.skeletons.new_year import INewYearTamagotchiController
            controller = dependency.instance(INewYearTamagotchiController)
            data = controller.getRaidData() or {}
            return bool(data.get('startTime') or data.get('duration'))
        except Exception:
            return False

    # ---- registration --------------------------------------------------

    def _buildTemplate(self):
        """Fresh settings page from the live raid data and current config."""
        from gui.modsSettingsApi import templates
        cfg = self._readConfig()
        history = self._history()
        options = [u'Авто — повторять последний поход']
        self._options = [[]]
        try:
            current = [int(x) for x in (cfg.get('replaySlots') or [])]
        except (TypeError, ValueError):
            current = []
        selected = 0
        for item in history[:5]:
            options.append(self._entryShort(item['when'], item['bonus'],
                                            item['duration'], item['slots'],
                                            item.get('current')))
            self._options.append(list(item['slots']))
            if current and sorted(current) == sorted(item['slots']):
                selected = len(self._options) - 1
        try:
            status = self._owner._statusShort()
            self._owner._log.debug('panel: status=%s', status)
        except Exception:
            status = u'нет данных'
            self._owner._log.debug('panel: status build failed:\n%s',
                                   traceback.format_exc())
        column1 = [
            templates.createCheckbox(
                u'Кормить енота', 'feedPet', bool(cfg.get('feed', True))),
            templates.createCheckbox(
                u'Забирать награду', 'takeReward',
                bool(cfg.get('receiveReward', True))),
            templates.createCheckbox(
                u'Отправлять в поход', 'sendRaid',
                bool(cfg.get('sendRaid', True))),
            templates.createCheckbox(
                u'Разрешать тратить золото на поход', 'allowGold',
                bool(int(cfg.get('allowGold', 0) or 0))),
            templates.createCheckbox(
                u'Использовать бусты', 'useBoosts',
                bool(cfg.get('speedup', True))),
            templates.createCheckbox(
                u'Обменивать мандаринки на монеты', 'autoExchange',
                self._asBool(cfg.get('autoExchange'))),
            templates.createCheckbox(
                u'Крутить автомат', 'autoSpin', self._asBool(cfg.get('autoSpin'))),
        ]
        repeatCount = int(cfg.get('repeatCount', 0) or 0)
        column2 = [
            templates.createRadioButtonGroup(
                u'Поход для повтора', 'raidChoice', options, selected),
            templates.createNumericStepper(
                u'Походов подряд (0 — без ограничений)', 'repeatTimes',
                repeatCount, 0, 50, 1, manual=True),
            templates.createLabel(
                u'Статус: %s' % status),
        ]
        # ModsSettingsAPI replaces the stored page only when settingsVersion
        # grows; a constant number froze the page at the first launch for good.
        version = max(_TEMPLATE_VERSION * 10000000000 + int(time.time()),
                      self._lastVersion + 1)
        self._lastVersion = version
        template = {'modDisplayName': u'вРотЕнот',
                    'settingsVersion': version,
                    'enabled': bool(cfg.get('enabled', True)),
                    'column1': column1, 'column2': column2}
        baseline = {'enabled': bool(cfg.get('enabled', True)),
                    'feedPet': bool(cfg.get('feed', True)),
                    'takeReward': bool(cfg.get('receiveReward', True)),
                    'sendRaid': bool(cfg.get('sendRaid', True)),
                    'allowGold': bool(int(cfg.get('allowGold', 0) or 0)),
                    'useBoosts': bool(cfg.get('speedup', True)),
                    'autoExchange': self._asBool(cfg.get('autoExchange')),
                    'autoSpin': self._asBool(cfg.get('autoSpin')),
                    'repeatTimes': repeatCount,
                    'raidChoice': selected}
        return template, options, baseline, status

    def _hookOpen(self, api):
        if self._openHooked:
            return
        try:
            if getattr(api, 'onWindowOpened', None) is None:
                return
            api.onWindowOpened += self._onWindowOpened
            self._openHooked = True
        except Exception:
            self._owner._log.debug('panel: open hook failed:\n%s',
                                   traceback.format_exc())

    def _onWindowOpened(self, *args):
        """Rebuild the page from live data before the window reads it."""
        if not self._registered:
            return
        try:
            from gui.modsSettingsApi import g_modsSettingsApi
            template, options, baseline, status = self._buildTemplate()
            key = (tuple(options), status)
            if key == self._lastKey:
                return
            self._baseline = baseline
            self._applied = {}
            self._lastKey = key
            try:
                g_modsSettingsApi.onSettingsChanged -= self._onChanged
            except Exception:
                pass
            g_modsSettingsApi.setModTemplate(self._LINKAGE, template,
                                             self._onChanged, None)
            self._owner._log.note('panel: refreshed on open: %d options, v=%s',
                                  len(options), template['settingsVersion'])
        except Exception:
            self._owner._log.debug('panel: refresh on open failed:\n%s',
                                   traceback.format_exc())

    def tryRegister(self, attempt=0):
        if self._registered:
            return
        try:
            from gui.modsSettingsApi import g_modsSettingsApi, templates
        except Exception:
            return
        try:
            history = self._history()
            if not self._raidDataReady() and attempt < 6:
                self._owner._log.debug('panel: raid data is not ready yet, '
                                       'retry %d in 20s', attempt)
                BigWorld.callback(20.0, lambda: self.tryRegister(attempt + 1))
                return
            if not history and attempt < 6:
                self._owner._log.debug('panel: no history yet, retry %d in 20s', attempt)
                BigWorld.callback(20.0, lambda: self.tryRegister(attempt + 1))
                return
            cfg = self._readConfig()
            template, options, baseline, status = self._buildTemplate()
            self._applied = {}
            self._baseline = baseline
            self._lastKey = (tuple(options), status)
            self._owner._log.debug('panel: template version=%s baseline=%s',
                                   template['settingsVersion'], self._baseline)
            self._owner._log.debug('panel: options=%s selected=%s repeats=%s '
                                   'checks=%s', options, baseline.get('raidChoice'),
                                   cfg.get('repeatCount'),
                                   dict((key, cfg.get(key)) for key in
                                        ('enabled', 'feed', 'receiveReward',
                                         'sendRaid', 'allowGold', 'speedup')))
            g_modsSettingsApi.setModTemplate(self._LINKAGE, template,
                                             self._onChanged, None)
            self._registered = True
            self._hookOpen(g_modsSettingsApi)
            self._owner._log.note('panel: settings page registered (%d options)',
                                  len(options))
        except Exception:
            self._owner._log.note('panel: registration failed:\n%s',
                                  traceback.format_exc())

    def _findSettings(self, args):
        """Take every dict in the callback args, later ones win.

        The API may pass the previous settings next to the new ones; reading
        the first dict then applies the state from before the click.
        """
        merged = {}
        for value in args:
            if isinstance(value, dict):
                merged.update(value)
        return merged

    @staticmethod
    def _asBool(value, default=False):
        """True only for real true-ish values: bool('false') is True, which
        silently turns panels into "always on"."""
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, long, float)):
            return value != 0
        if isinstance(value, basestring):
            return value.strip().lower() in ('1', 'true', 'yes', 'on', 'y', 't')
        if value is None:
            return default
        return bool(value)

    def _onChanged(self, *args):
        try:
            settings = self._findSettings(args)
            if not settings:
                return
            self._owner._log.note('panel: raw settings=%r', settings)
            applied = self._applied or dict(self._baseline or {})
            if applied and all(settings.get(key) == value
                               for key, value in applied.items()):
                self._owner._log.debug('panel: settings unchanged, ignored')
                return
            cfg = self._readConfig()
            changed = []
            bools = (('enabled', 'enabled'), ('modEnabled', 'enabled'),
                     ('feedPet', 'feed'), ('takeReward', 'receiveReward'),
                     ('sendRaid', 'sendRaid'), ('useBoosts', 'speedup'),
                     ('autoExchange', 'autoExchange'), ('autoSpin', 'autoSpin'))
            for key, cfgKey in bools:
                if key not in settings:
                    continue
                value = self._asBool(settings[key], bool(cfg.get(cfgKey, _DEFAULTS[cfgKey])))
                if applied and key in applied and applied[key] == settings[key] \
                        and value == self._asBool(cfg.get(cfgKey, _DEFAULTS[cfgKey])):
                    continue
                if bool(cfg.get(cfgKey, _DEFAULTS[cfgKey])) != value:
                    changed.append(cfgKey)
                cfg[cfgKey] = value
            if 'allowGold' in settings:
                # the checkbox is a bool, the config key is an int (0/1)
                value = self._asBool(settings['allowGold'],
                                     bool(int(cfg.get('allowGold', 0) or 0)))
                current = bool(int(cfg.get('allowGold', 0) or 0))
                if not (applied and 'allowGold' in applied
                        and applied['allowGold'] == settings['allowGold']
                        and value == current):
                    if current != value:
                        changed.append('allowGold')
                    cfg['allowGold'] = 1 if value else 0
            if 'repeatTimes' in settings:
                try:
                    repeats = max(0, int(settings['repeatTimes']))
                except (TypeError, ValueError):
                    repeats = None
                if repeats is not None and repeats != int(cfg.get('repeatCount', 0) or 0):
                    cfg['repeatCount'] = repeats
                    changed.append('repeatCount')
            if 'raidChoice' in settings and (
                    not applied or settings.get('raidChoice') != applied.get('raidChoice')):
                try:
                    index = int(settings['raidChoice'])
                except (TypeError, ValueError):
                    index = 0
                if 0 <= index < len(self._options):
                    slots = list(self._options[index])
                    # "Авто" is index 0 (slots == []): picking it must still
                    # force repeat mode, otherwise a clean config stays in the
                    # auto-picker ("preset") policy and never repeats the raid.
                    if slots != list(cfg.get('replaySlots') or []):
                        cfg['replaySlots'] = slots
                        changed.append('replaySlots')
                    if cfg.get('recipePolicy') != 'repeat':
                        cfg['recipePolicy'] = 'repeat'
                        changed.append('recipePolicy')
            self._applied = dict((key, settings.get(key)) for key in settings)
            if not changed:
                self._owner._log.note('panel: nothing to apply (values match config)')
                return
            self._owner._log.note('panel: applied %s -> %s', ', '.join(changed),
                                  dict((key, cfg.get(key)) for key in
                                       ('enabled', 'feed', 'receiveReward', 'sendRaid',
                                        'allowGold', 'speedup', 'autoExchange',
                                        'autoSpin', 'repeatCount', 'replaySlots',
                                        'recipePolicy')))
            self._writeConfig(cfg)
            self._owner._maybeReloadConfig()
        except Exception:
            self._owner._log.note('panel: change handler failed:\n%s',
                                  traceback.format_exc())


def _statComponents(value):
    """Component ids carried by a raidStatistics entry (hand-made raids have only these)."""
    try:
        if not isinstance(value, dict):
            return []
        for key in ('components', 'componentIDs'):
            raw = value.get(key)
            if raw:
                slots = [int(x) for x in raw]
                if len(slots) == 3:
                    return slots
    except (TypeError, ValueError):
        pass
    return []


def _firstDuration(data):
    rewards = data.get('rewards') or []
    if not rewards:
        return 0
    first = rewards[0]
    if isinstance(first, dict):
        try:
            return int(first.get('duration', 0) or 0)
        except Exception:
            return 0
    return 0


def _stateName(RaidState, state):
    for name in ('ACTIVE', 'FINISHED', 'NOT_ACTIVE'):
        if getattr(RaidState, name) == state:
            return name
    return str(state)


def _thousands(value):
    text = str(int(value))
    parts = []
    while len(text) > 3:
        parts.insert(0, text[-3:])
        text = text[:-3]
    parts.insert(0, text)
    return u' '.join(parts)


def _short(value, limit=200):
    try:
        text = repr(value)
    except Exception:
        return '<unrepr>'
    if len(text) > limit:
        return text[:limit] + '...'
    return text


def _jsonValue(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(_jsonValue(v) for v in value) + ']'
    return '"%s"' % str(value)


_g_autoRaid = _AutoRaid()
_g_autoRaid.start()
