'use strict';

// Compose authenticated account rows with the account's cloud dictionary.
// The caller must fetch both using the same authenticated user context.
function cloudMcpSnapshot(rows, baseWords) {
  const state = new Map(rows.map(({ k, v }) => [k, v]));
  const list = key => Array.isArray(state.get(key)) ? state.get(key) : [];
  const overlay = state.get('wh_baseov_v1') || {};
  const removed = new Set(Array.isArray(overlay.rm) ? overlay.rm : []);
  const words = [...new Set([
    ...baseWords.filter(word => !removed.has(word)),
    ...(Array.isArray(overlay.add) ? overlay.add : []),
    ...list('wh_custom_v1')
  ])].filter(word => typeof word === 'string' && /^[a-z]{2,}$/.test(word)).sort();
  const blacklist = new Set(list('wh_bl_v1'));
  const valid = new Set(list('wh_valid_v1'));
  const bot = state.get('wh_discord_candidates_v1') || {};
  return {
    words,
    presets: state.get('wh_presets_v3') || {},
    matches: list('wh_matches_v1'),
    matchInbox: list('wh_match_inbox_v1'),
    notes: list('wh_notes_v1'),
    trap(prefix, {limit = 30, offset = 0} = {}) {
      if (!/^[a-z]{1,7}$/.test(prefix)) throw Error('Invalid trap prefix');
      const solves = [], triggers = [];
      for (const word of words) {
        if (word === prefix) continue;
        if (word.startsWith(prefix)) solves.push(word);
        if (word.endsWith(prefix)) triggers.push(word);
      }
      const report = Object.hasOwn(bot, prefix) ? bot[prefix] : null;
      const returnRoutes = [];
      for (const opponentWord of solves.slice(offset,offset + limit)) {
        for (let length = Math.min(7,opponentWord.length-1); length >= 1; length--) {
          const suffix = opponentWord.slice(-length);
          const replies = triggers.filter(word => word !== opponentWord && word !== suffix && word.startsWith(suffix));
          if (!replies.length) continue;
          const checked = Object.hasOwn(bot,suffix) ? bot[suffix] : null;
          returnRoutes.push({opponentWord,suffix,length,replies:replies.slice(0,20),replyCount:replies.length,
            status:blacklist.has(suffix) ? 'blacklist' : valid.has(suffix) ? 'valid' : 'unchecked',
            botValid:checked?.ok ?? null,spawnConfirmedForRound:false});
        }
      }
      return {
        prefix, status: blacklist.has(prefix) ? 'blacklist' : valid.has(prefix) ? 'valid' : 'unchecked',
        dictionary: { solve:solves.length, trigger:triggers.length },
        solveWords:solves.slice(offset,offset + limit), triggerWords:triggers.slice(offset,offset + limit),
        returnRoutes, offset, limit,
        nextSolveOffset:offset + limit < solves.length ? offset + limit : null,
        nextTriggerOffset:offset + limit < triggers.length ? offset + limit : null,
        moreSolves:offset + limit < solves.length, moreTriggers:offset + limit < triggers.length,
        evidence:'Exact matches in the synced dictionary. These are words, not spawnable extensions of the prefix. Return routes search the complete trigger list and include shorter suffixes. Filter routes by supported length and blacklist/bot validity; actual spawn, bans and used words are not known for the live round.',
        bot: { solve: report?.sol ?? null, trigger: report?.trig ?? null, valid: report?.ok ?? null }
      };
    }
  };
}
module.exports = { cloudMcpSnapshot };
