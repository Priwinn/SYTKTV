// SYTKTV romanization: per-character readings for CJK lyrics, rendered as
// <ruby> annotations so each reading sits over its character. Han -> pinyin
// (tone marks) or romaji when the line contains kana; kana -> Hepburn
// (algorithmic table); Hangul syllables -> Revised Romanization
// (algorithmic jamo decomposition). Readings data (generated from pypinyin
// / pykakasi dictionaries) lives in romanization_data.js.
// Known limits: readings are per-character (first dictionary reading), so
// polyphonic characters (e.g. 行 háng/xíng) can be wrong in context.
// Japanese additionally uses a curated compound-word table
// (WORD_READINGS, longest-match) for common words whose reading differs
// from per-character concatenation; unlisted compounds fall back to
// per-character readings and can still be wrong (rendaku etc.).
(function (global) {
  "use strict";

  const data = global.SYTKTVRomajiData || { han: {}, kanji: {} };
  const HAN = data.han || {};
  const KANJI = data.kanji || {};

  // --- Hangul (Revised Romanization, per syllable) ---
  const INITIAL = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"];
  const MEDIAL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i"];
  const FINAL = ["", "k", "kk", "ks", "n", "nj", "nh", "t", "l", "lk", "lm", "lp", "ls", "lt", "lp", "lh", "m", "p", "ps", "t", "ss", "ng", "t", "t", "k", "t", "p", "t"];

  function romanizeHangul(ch) {
    const cp = ch.codePointAt(0) - 0xac00;
    if (cp < 0 || cp > 11171) return null;
    const i = Math.floor(cp / 588);
    const m = Math.floor((cp % 588) / 28);
    const f = cp % 28;
    return INITIAL[i] + MEDIAL[m] + FINAL[f];
  }

  // Contextual Revised Romanization over a whole hangul run: port of the
  // standard pronunciation rules (final neutralization, ㅎ handling,
  // double/single final liaison) applied syllable-by-syllable in place,
  // exactly like the reference algorithm. Returns one romaji string per
  // syllable (liaison moves consonants across syllable boundaries, so
  // tokens reflect the moved sounds).
  const CODA7 = { 1: "k", 4: "n", 7: "t", 8: "l", 16: "m", 17: "p", 21: "ng" };
  const FINAL_TO_INITIAL = { 1: 0, 2: 1, 4: 2, 7: 3, 8: 5, 16: 6, 17: 7, 19: 9, 20: 10, 21: 11, 22: 12, 23: 14, 24: 15, 25: 16, 26: 17, 27: 18 };
  const DOUBLE_FINAL = {
    3: [1, 19], 5: [4, 22], 6: [4, 27], 9: [8, 1], 10: [8, 16], 11: [8, 17],
    12: [8, 19], 13: [8, 25], 14: [8, 26], 15: [8, 27], 18: [17, 19],
    // NOTE: no entry for 20 (ㅆ) — it liaisons as a single final (onset ㅆ),
    // matching the reference implementation's behavior.
  };
  // Standard Pronunciation Art.20 exceptions: ㄴ+ㄹ is pronounced ㄴ+ㄴ
  // (not liquidized to ㄹ+ㄹ) in these Sino-Korean words (신문로 etc.).
  const N_R_TO_N_WORDS = [
    "의견란", "임진란", "생산량", "결단력", "공권력", "동원령",
    "상견례", "횡단로", "이원론", "입원료", "구근류", "신문로",
  ];
  function hangulRunRomaji(run) {
    const syl = [...run].map((ch) => {
      const cp = ch.codePointAt(0) - 0xac00;
      return { i: Math.floor(cp / 588), m: Math.floor((cp % 588) / 28), f: cp % 28 };
    });
    // Boundary indices (left syllable of the pair) where ㄴ+ㄹ stays ㄴ+ㄴ.
    const nRBoundary = new Set();
    for (const word of N_R_TO_N_WORDS) {
      let start = run.indexOf(word);
      while (start !== -1) {
        for (let off = 0; off < word.length - 1; off++) {
          if (syl[start + off].f === 4 && syl[start + off + 1].i === 5) {
            nRBoundary.add(start + off);
          }
        }
        start = run.indexOf(word, start + 1);
      }
    }
    // 잡+히/혀 aspiration boundary (잡혀 [자펴] japyeo; nouns keep ㅎ).
    const hAspBoundary = new Set();
    for (let idx = 0; idx < run.length - 1; idx++) {
      if (run[idx] === "잡" && syl[idx].f === 17 && syl[idx + 1].i === 18 &&
          (syl[idx + 1].m === 6 || syl[idx + 1].m === 20)) {
        hAspBoundary.add(idx);
      }
    }
    for (let idx = 0; idx < syl.length; idx++) {
      const s = syl[idx];
      const nxt = syl[idx + 1] || null;
      const beforeC = s.f !== 0 && nxt && nxt.i !== 11;
      const beforeV = s.f !== 0 && nxt && nxt.i === 11;
      const isLast = s.f !== 0 && !nxt;
      // 1) Final neutralization before a consonant or word-finally.
      if (isLast || beforeC) {
        if ([2, 24, 3, 9].includes(s.f)) s.f = 1;
        else if ([19, 20, 22, 23, 25].includes(s.f)) s.f = 7;
        else if ([26, 18, 14].includes(s.f)) s.f = 17;
        else if (s.f === 5) s.f = 4;
        else if ([11, 12, 13].includes(s.f)) s.f = 8;
        else if (s.f === 10) s.f = 16;
      }
      // 2) ㅎ finals (27=ㅎ, 6=ㄶ, 15=ㅀ).
      if ([27, 6, 15].includes(s.f)) {
        const without = { 6: 4, 15: 8, 27: 0 };
        if (nxt) {
          if ([0, 3, 12, 9].includes(nxt.i)) {
            s.f = without[s.f];
            nxt.i = { 0: 15, 3: 16, 12: 14, 9: 10 }[nxt.i];
          } else if (nxt.i === 2) {
            s.f = s.f === 27 ? 4 : without[s.f];
          } else if (nxt.i === 11) {
            s.f = without[s.f];
          } else if (nxt.i === 5) {
            if (s.f === 15) s.f = 8;
          } else if (s.f === 27) {
            s.f = 0;
          }
        } else {
          s.f = without[s.f];
        }
      }
      // 2.5) Palatalization before ㅣ (Art.17): ㄷ/ㅌ/ㅅ finals move to
      // the next onset as ㅈ/ㅊ; ㄷ before 히 becomes ㅊ.
      if (nxt && nxt.m === 20) {
        if (nxt.i === 11 && s.f === 7) { s.f = 0; nxt.i = 12; }
        else if (nxt.i === 11 && (s.f === 25 || s.f === 19)) { s.f = 0; nxt.i = 14; }
        else if (nxt.i === 11 && s.f === 13) { s.f = 8; nxt.i = 14; }
        else if (nxt.i === 18 && s.f === 7) { s.f = 0; nxt.i = 14; }
      }
      if (hAspBoundary.has(idx) && nxt) {
        // 잡혀 -> 자펴: ㅂ+ㅎ merge to ㅍ (renders p, ㅎ dropped).
        s.f = 0;
        nxt.i = 17;
      }
      // 3) Double-final liaison: second half moves to next onset.
      if (DOUBLE_FINAL[s.f] && nxt && nxt.i === 11) {
        const [first, second] = DOUBLE_FINAL[s.f];
        s.f = first;
        nxt.i = FINAL_TO_INITIAL[second];
      }
      // 4) Assimilation (Art.18-20):
      // - ㄹ onset after a final: ㄴ-final liquidizes to ㄹ (Art.20,
      //   unless an exception word), after ㅁ/ㅇ finals becomes ㄴ
      //   (Art.19), after ㄱ/ㅂ finals becomes ㄴ and the final
      //   nasalizes to ㅇ/ㅁ.
      // - Obstruent final (ㄱ/ㄷ/ㅂ) before a ㄴ/ㅁ onset nasalizes
      //   to ㅇ/ㄴ/ㅁ (Art.18).
      // - ㄹ final before a ㄴ onset: the ㄴ becomes ㄹ (Art.20).
      if (nxt) {
        if (nxt.i === 5) {
          if (s.f === 4) {
            if (nRBoundary.has(idx)) nxt.i = 2;
            else s.f = 8;
          } else if (s.f === 16 || s.f === 21) {
            nxt.i = 2;
          } else if (s.f === 1) {
            s.f = 21;
            nxt.i = 2;
          } else if (s.f === 17) {
            s.f = 16;
            nxt.i = 2;
          }
        } else if ((nxt.i === 2 || nxt.i === 6) && (s.f === 1 || s.f === 7 || s.f === 17)) {
          s.f = { 1: 21, 7: 4, 17: 16 }[s.f];
        } else if (s.f === 8 && nxt.i === 2) {
          nxt.i = 5;
        }
      }
      // 5) Single-final liaison: final moves to next onset (except ㅇ).
      if (nxt && beforeV && nxt.i === 11 && s.f !== 21 && s.f !== 0) {
        nxt.i = FINAL_TO_INITIAL[s.f];
        s.f = 0;
      }
    }
    // ㄹ onset after a ㄹ coda renders l (RR: ㄹㄹ -> ll).
    return syl.map((s, idx) => {
      const init = (s.i === 5 && idx > 0 && syl[idx - 1].f === 8) ? "l" : INITIAL[s.i];
      return init + MEDIAL[s.m] + (CODA7[s.f] !== undefined ? CODA7[s.f] : FINAL[s.f] || "");
    });
  }

  // --- Kana (Hepburn; katakana folded to hiragana by codepoint - 0x60) ---
  const KANA = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "を": "wo", "ん": "n",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
  };
  const KANA_COMBO = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho",
    "じゃ": "ja", "じゅ": "ju", "じょ": "jo",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
  };
  const MACRON = { a: "ā", i: "ī", u: "ū", e: "ē", o: "ō" };

  function foldKana(ch) {
    const cp = ch.codePointAt(0);
    if (cp >= 0x30a1 && cp <= 0x30fa) return String.fromCodePoint(cp - 0x60);
    return ch;
  }
  function kanaRomaji(ch) {
    return KANA[foldKana(ch)] || null;
  }
  function kanaAt(chars, i) {
    // romaji for the kana unit starting at i (handles combos); null if not kana
    const ch = chars[i];
    if (ch == null) return null;
    const folded = foldKana(ch);
    if (!KANA[folded]) return null;
    const next = chars[i + 1] || "";
    const combo = KANA_COMBO[folded + foldKana(next)];
    if (combo && next) return { romaji: combo, consumed: 2 };
    return { romaji: KANA[folded], consumed: 1 };
  }

  function isHangul(ch) {
    const cp = ch.codePointAt(0);
    return cp >= 0xac00 && cp <= 0xd7a3;
  }
  function isKana(ch) {
    const cp = ch.codePointAt(0);
    return cp >= 0x3040 && cp <= 0x30ff;
  }
  function isHan(ch) {
    const cp = ch.codePointAt(0);
    return (
      (cp >= 0x3400 && cp <= 0x4dbf) ||
      (cp >= 0x4e00 && cp <= 0x9fff) ||
      (cp >= 0xf900 && cp <= 0xfaff) ||
      (cp >= 0x20000 && cp <= 0x2a6df)
    );
  }

  function escapeHtml(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // Size the reading so its width roughly matches the base character(s)
  // (~1em per char): shrink the rt font as the reading gets longer.
  function rtHtml(base, rom, widthChars) {
    const w = widthChars || [...base].length || 1;
    const fs = Math.min(0.5, (w * 1.02) / Math.max(1, rom.length * 0.52)).toFixed(2);
    return `<ruby>${escapeHtml(base)}<rt style="font-size:${fs}em">${escapeHtml(rom)}</rt></ruby>`;
  }

  // Single-kanji reading overrides: first-variant dictionary readings are
  // often the on'yomi where lyrics use the kun reading (君 kun -> kimi).
  const KANJI_OVERRIDES = {
    "君": "kimi", "人": "hito", "何": "nani", "誰": "dare", "達": "tachi",
    "金": "kane", "月": "tsuki", "日": "hi", "僕": "boku", "俺": "ore", "私": "watashi",
  };

  // Common compound words whose reading differs from per-character
  // concatenation (suppletive/unexpected readings, rendaku, sokuon).
  // Matched longest-first during annotation in Japanese mode; the ruby
  // spans the whole word. Romaji style matches the kanji map (ou, not ō).
  const WORD_READINGS = {
    "今日は": "konnichiwa", "今日": "konnichi", "明日": "ashita", "昨日": "kinou",
    "今朝": "kesa", "今夜": "konya", "今晩": "konban", "毎朝": "maiasa", "毎晩": "maiban",
    "毎日": "mainichi", "毎年": "mainen", "今年": "kotoshi", "来年": "rainen", "去年": "kyonen",
    "一年": "ichinen", "一番": "ichiban", "二番": "niban", "世界": "sekai", "日本": "nihon",
    "日本人": "nihonjin", "東京": "toukyou", "大阪": "oosaka", "京都": "kyouto",
    "学校": "gakkou", "大学": "daigaku", "高校": "koukou", "中学": "chuugaku", "小学校": "shougakkou",
    "先生": "sensei", "学生": "gakusei", "友達": "tomodachi", "家族": "kazoku", "子供": "kodomo",
    "大人": "otona", "男の子": "otokonoko", "女の子": "onnanoko", "彼氏": "kareshi", "彼女": "kanojo",
    "恋人": "koibito", "父親": "chichioya", "母親": "hahaoya", "お母さん": "okaasan", "お父さん": "otousan",
    "お兄さん": "oniisan", "お姉さん": "oneesan", "私達": "watashitachi", "君達": "kimitachi",
    "人間": "ningen", "一人": "hitori", "二人": "futari", "他人": "tanin", "友人": "yuujin",
    "誰か": "dareka", "誰も": "daremo", "何か": "nanika", "何も": "nanimo", "何故": "naze",
    "大切": "taisetsu", "大事": "daiji", "本当": "hontou", "本当に": "hontouni",
    "一緒": "issho", "一緒に": "isshoni", "全部": "zenbu", "全て": "subete", "大丈夫": "daijoubu",
    "絶対": "zettai", "必ず": "kanarazu", "確か": "tashika",
    "笑顔": "egao", "涙声": "namidagoe", "夕焼け": "yuuyake", "朝焼け": "asayake",
    "夜空": "yozora", "星空": "hoshizora", "青空": "aozora", "桜": "sakura", "桜色": "sakurairo",
    "花火": "hanabi", "海辺": "umibe", "浜辺": "hamabe", "春風": "harukaze", "秋空": "akisora", "冬空": "fuyuzora",
    "宇宙": "uchuu", "天空": "tenkuu", "太陽": "taiyou", "地球": "chikyuu", "季節": "kisetsu",
    "空港": "kuukou", "写真": "shashin", "映画": "eiga", "音楽": "ongaku", "歌声": "utagoe",
    "言葉": "kotoba", "約束": "yakusoku", "奇跡": "kiseki", "運命": "unmei", "希望": "kibou",
    "未来": "mirai", "過去": "kako", "現在": "genzai", "幸せ": "shiawase", "幸福": "kouhuku",
    "不幸": "fukou", "時間": "jikan", "週間": "shuukan",
    "一月": "ichigatsu", "二月": "nigatsu", "三月": "sangatsu", "四月": "shigatsu", "五月": "gogatsu",
    "六月": "rokugatsu", "七月": "shichigatsu", "八月": "hachigatsu", "九月": "kugatsu", "十月": "juugatsu",
    "十一月": "juuigatsu", "十二月": "juunigatsu",
    "月曜日": "getuyoubi", "火曜日": "kayoubi", "水曜日": "suiyoubi", "木曜日": "mokuyoubi",
    "金曜日": "kinyoubi", "土曜日": "doyoubi", "日曜日": "nichiyoubi",
    "誕生日": "tanjoubi", "一日": "ichinichi", "日々": "hibi", "金色": "kin'iro", "お金": "okane",
    "僕ら": "bokura", "俺達": "oretachi", "隣": "tonari", "背中": "senaka", "気持ち": "kimochi",
    "感じる": "kanjiru", "感じ": "kanji", "大好き": "daisuki", "大嫌い": "daikirai", "愛してる": "aishiteru",
    "会いたい": "aitai", "抱っこ": "dakko", "木漏れ日": "komorebi", "一生": "isshou",
    "夏祭り": "natsumatsuri", "祭り": "matsuri", "お祭り": "omatsuri", "花見": "hanami", "紅葉": "momiji",
    "夕日": "yuuhi", "朝日": "asahi", "月明かり": "tsukiakari", "明かり": "akari", "灯り": "akari",
    "眩しい": "mabushii", "輝く": "kagayaku", "輝き": "kagayaki", "光る": "hikaru",
    "冷たい": "tsumetai", "温かい": "atatakai", "優しい": "yasashii", "嬉しい": "ureshii",
    "悲しい": "kanashii", "寂しい": "sabishii", "難しい": "muzukashii", "明るい": "akarui",
    "暗い": "kurai", "美しい": "utsukushii", "正しい": "tadashii", "狭い": "semai", "若い": "wakai",
    "涼しい": "suzushii",
    "生きる": "ikiru", "死ぬ": "shinu", "帰る": "kaeru", "出かける": "dekakeru", "始まる": "hajimaru",
    "終わる": "owaru", "笑う": "warau", "歩く": "aruku", "働く": "hataraku", "休む": "yasumu",
    "起きる": "okiru", "踊る": "odoru", "壊れる": "kowareru", "離れる": "hanareru",
    "忘れる": "wasureru", "覚える": "oboeru", "見つける": "mitsukeru", "伝える": "tsutaeru",
    "祈る": "inoru", "信じる": "shinjiru", "聞こえる": "kikoeru", "見える": "mieru",
    "分かる": "wakaru", "走る": "hashiru", "歌う": "utau", "落ちる": "ochiru", "届く": "todoku",
    "届ける": "todokeru", "寄り添う": "yorisou", "抱きしめる": "dakishimeru", "考える": "kangaeru",
    "思い出": "omoide", "思い出す": "omoidasu", "出会い": "deai", "再会": "saikai",
    "別れ": "wakare", "別れる": "wakareru", "旅立ち": "tabidachi", "旅人": "tabibito",
    "帰り道": "kaerimichi", "永遠": "eien",
  };
  const MAX_WORD_LEN = Math.max(...Object.keys(WORD_READINGS).map((w) => [...w].length));

  // Chinese readings of 了 and 着/著 by phrase; the longest phrase around the
  // character wins, so longer entries undo a shorter match (为了解脱). Phrases
  // with 着 also match 著. The app parses this table too (romanization/data.py).
  const ZH_PHRASES = {
    "liǎo": "了解 了不起 了结 了結 了断 了斷 不了了之 没完没了 沒完沒了 一了百了 一目了然 了然于心 了然於心 了如指掌 简单明了 簡單明了 了却心愿 了卻心願 了无痕 了無痕 了无牵挂 了無牽掛 了无遗憾 了無遺憾 未了 末了",
    "le": "了解脱 了解脫 了解释 了解釋 了解开 了解開 了解决 了解決 了解放 了解药 了解藥 了结果 了結果 了结局 了結局 了结束 了結束 了结婚 了結婚 了断线 了斷線 了断肠 了斷腸 觉得了 覺得了 懂得了 记得了 記得了 晓得了 曉得了 认得了 認得了 获得了 獲得了 取得了 赢得了 贏得了 值得了 舍得了 捨得了 显得了 顯得了 变得了 變得了",
    "zháo": "睡着 找着了 猜着了 着急 着迷 着火 着凉 着涼 着魔 着慌",
    "zhuó": "执着 執着 衣着 着装 着裝 着陆 着陸 沉着 附着 着实 着實 没着落 沒着落 有着落 无着落 無着落",
    "zhe": "沉睡着 着急忙 着迷人 着迷茫 着迷雾 着迷霧 着迷离 着迷離 着迷路 着迷宫 着迷宮 着火车 着火車 着火光 着火焰 着火花 着凉风 着涼風 着凉爽 着涼爽 着魔鬼 着魔法 着慌张 着慌張 着慌乱 着慌亂 觉得着 覺得着 记得着 記得着",
    "zhù": "著名 著作 著称 著稱 显著 顯著 名著 巨著 原著 译著 譯著 专著 專著 论著 論著 昭著 卓著 土著 编著 編著",
  };
  const ZH_PHRASE_READING = new Map();
  for (const [reading, phrases] of Object.entries(ZH_PHRASES)) {
    for (const phrase of phrases.split(" ")) ZH_PHRASE_READING.set(phrase, reading);
  }
  const ZH_MAX_PHRASE = Math.max(...[...ZH_PHRASE_READING.keys()].map((p) => p.length));

  // Reading of 了/着/著 at run[k]; mirrored by romanization/chinese.py.
  function zhParticleReading(run, k) {
    for (let len = Math.min(ZH_MAX_PHRASE, run.length); len > 1; len--) {
      for (let s = Math.max(0, k - len + 1); s <= k && s + len <= run.length; s++) {
        const part = run.slice(s, s + len).join("");
        const reading = ZH_PHRASE_READING.get(part) || ZH_PHRASE_READING.get(part.replace(/著/g, "着"));
        if (reading) return reading;
      }
    }
    // 忘不了, 忘得了, 睡不着, 找得着: the "can / can't" complement.
    const complement = run[k - 1] === "不" || (run[k - 1] === "得" && k > 1);
    if (run[k] === "了") return complement ? "liǎo" : "le";
    return complement ? "zháo" : "zhe";
  }

  function zhReading(run, k) {
    return "了着著".includes(run[k]) ? zhParticleReading(run, k) : HAN[run[k]] || null;
  }

  function annotate(text) {
    const chars = [...(text || "")];
    const hasKana = chars.some(isKana);
    let html = "";
    let lastVowel = "";
    // Buffered per-word grouping: consecutive unmatched CJK units flush
    // as ONE ruby group (word), so romanization aligns to lyric words
    // (which are space-separated in most lyric text) instead of per char.
    let bufBase = "";
    let bufRom = "";
    let bufWidth = 0;
    let bufHasNull = false;
    function noteVowel(rom) {
      const v = rom && rom.match(/[aeiouāīūēō]/g);
      if (v) lastVowel = v[v.length - 1];
    }
    function flushBuffer() {
      if (!bufBase) return;
      if (bufHasNull) {
        html += escapeHtml(bufBase);
      } else {
        html += rtHtml(bufBase, bufRom, bufWidth);
      }
      bufBase = "";
      bufRom = "";
      bufWidth = 0;
      bufHasNull = false;
    }
    function pushUnit(base, rom) {
      bufBase += base;
      bufWidth += [...base].length;
      if (rom) {
        bufRom += rom;
        noteVowel(rom);
      } else {
        bufHasNull = true;
      }
    }
    for (let i = 0; i < chars.length; i++) {
      const ch = chars[i];
      // Hangul runs: one ruby group per run (word), contextual RR inside.
      if (isHangul(ch)) {
        flushBuffer();
        let j = i;
        while (j < chars.length && isHangul(chars[j])) j++;
        const run = chars.slice(i, j).join("");
        const roms = hangulRunRomaji(run);
        html += rtHtml(run, roms.join(""), roms.length);
        i = j - 1;
        continue;
      }
      if (hasKana && isHan(ch)) {
        // Japanese compound words: longest-match against WORD_READINGS,
        // rendered as one ruby group over the whole word.
        let wordRom = null;
        let wordLen = 0;
        const maxLen = Math.min(MAX_WORD_LEN, chars.length - i);
        for (let len = maxLen; len >= 2; len--) {
          const sub = chars.slice(i, i + len).join("");
          if (WORD_READINGS[sub]) {
            wordRom = WORD_READINGS[sub];
            wordLen = len;
            break;
          }
        }
        if (wordRom) {
          flushBuffer();
          html += rtHtml(chars.slice(i, i + wordLen).join(""), wordRom, wordLen);
          noteVowel(wordRom);
          i += wordLen - 1;
          continue;
        }
        pushUnit(ch, KANJI_OVERRIDES[ch] || KANJI[ch] || null);
        continue;
      }
      if (!hasKana && isHan(ch)) {
        // Chinese: group consecutive han chars into one ruby (word).
        let j = i;
        while (j < chars.length && isHan(chars[j])) j++;
        const run = chars.slice(i, j);
        const roms = run.map((_, k) => zhReading(run, k));
        if (roms.every(Boolean)) {
          flushBuffer();
          html += rtHtml(run.join(""), roms.join(" "), run.length);
        } else {
          for (let k = 0; k < run.length; k++) pushUnit(run[k], roms[k]);
        }
        i = j - 1;
        continue;
      }
      if (hasKana && isKana(ch)) {
        if (ch === "ー") {
          pushUnit(ch, lastVowel ? MACRON[lastVowel] || null : null);
        } else if (ch === "っ" || ch === "ッ") {
          const nxt = kanaAt(chars, i + 1);
          pushUnit(ch, nxt && nxt.romaji && !/^[aeiou]/.test(nxt.romaji) ? nxt.romaji[0] : null);
        } else {
          const u = kanaAt(chars, i);
          if (u) {
            pushUnit(chars.slice(i, i + u.consumed).join(""), u.romaji);
            i += u.consumed - 1;
          } else {
            flushBuffer();
            html += escapeHtml(ch);
          }
        }
        continue;
      }
      // Latin / punctuation / whitespace: break the current group.
      flushBuffer();
      html += escapeHtml(ch);
    }
    flushBuffer();
    return html;
  }

  global.SYTKTVRomaji = {
    annotate,
    romanizeHangul,
    _internals: { kanaAt, kanaRomaji, isHangul, isKana, isHan, rtHtml, WORD_READINGS, KANJI_OVERRIDES, hangulRunRomaji },
  };
})(globalThis);
