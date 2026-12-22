/* vote-trace.js: draws the trace of a Curve DAO vote (the JSON document of `vote_trace.record`) as rows of calls.
 *
 *   VoteTrace.mount(element, [{doc}, {src: "votes/ownership-1541.json", head}], {title})
 *
 * No dependencies. The same file runs in Node for everything that needs no page: `norm`, `head`, `verify`,
 * `changes`, `keccak256`, `decodeAbi`. `verify` re-derives every row of the script from the calldata that would be
 * signed, so the page does not have to be trusted for what it shows. */
(function (root) {
  'use strict';

  // ------------------------------------------------------------------ bytes, keccak, ABI

  const toHex = (bytes) => '0x' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  const fromHex = (hex) => {
    const s = hex.startsWith('0x') ? hex.slice(2) : hex;
    const out = new Uint8Array(s.length >> 1);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(s.substr(i * 2, 2), 16);
    return out;
  };
  const concat = (...parts) => {
    const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let at = 0;
    for (const p of parts) { out.set(p, at); at += p.length; }
    return out;
  };

  const RC = ['0000000000000001', '0000000000008082', '800000000000808a', '8000000080008000', '000000000000808b', '0000000080000001',
    '8000000080008081', '8000000000008009', '000000000000008a', '0000000000000088', '0000000080008009', '000000008000000a',
    '000000008000808b', '800000000000008b', '8000000000008089', '8000000000008003', '8000000000008002', '8000000000000080',
    '000000000000800a', '800000008000000a', '8000000080008081', '8000000000008080', '0000000080000001', '8000000080008008'].map((h) => BigInt('0x' + h));
  const ROTC = [1, 3, 6, 10, 15, 21, 28, 36, 45, 55, 2, 14, 27, 41, 56, 8, 25, 43, 62, 18, 39, 61, 20, 44].map(BigInt);
  const PILN = [10, 7, 11, 17, 18, 3, 5, 16, 8, 21, 24, 4, 15, 23, 19, 13, 12, 2, 20, 14, 22, 9, 6, 1];
  const M64 = (1n << 64n) - 1n;
  const rotl = (v, n) => ((v << n) | (v >> (64n - n))) & M64;

  function keccak256(input) {
    const data = typeof input === 'string' ? new TextEncoder().encode(input) : input;
    const rate = 136;
    const padded = new Uint8Array(Math.ceil((data.length + 1) / rate) * rate);
    padded.set(data);
    padded[data.length] ^= 0x01;
    padded[padded.length - 1] ^= 0x80;
    const s = new Array(25).fill(0n);
    for (let at = 0; at < padded.length; at += rate) {
      for (let i = 0; i < rate / 8; i++) {
        let lane = 0n;
        for (let b = 7; b >= 0; b--) lane = (lane << 8n) | BigInt(padded[at + i * 8 + b]);
        s[i] ^= lane;
      }
      for (let round = 0; round < 24; round++) {
        const c = [0, 1, 2, 3, 4].map((x) => s[x] ^ s[x + 5] ^ s[x + 10] ^ s[x + 15] ^ s[x + 20]);
        for (let x = 0; x < 5; x++) {
          const d = c[(x + 4) % 5] ^ rotl(c[(x + 1) % 5], 1n);
          for (let y = 0; y < 25; y += 5) s[x + y] ^= d;
        }
        let current = s[1];
        for (let i = 0; i < 24; i++) {
          const next = s[PILN[i]];
          s[PILN[i]] = rotl(current, ROTC[i]);
          current = next;
        }
        for (let y = 0; y < 25; y += 5) {
          const row = s.slice(y, y + 5);
          for (let x = 0; x < 5; x++) s[y + x] = row[x] ^ (~row[(x + 1) % 5] & M64 & row[(x + 2) % 5]);
        }
        s[0] ^= RC[round];
      }
    }
    const out = new Uint8Array(32);
    for (let i = 0; i < 4; i++) for (let b = 0; b < 8; b++) out[i * 8 + b] = Number((s[i] >> BigInt(8 * b)) & 0xffn);
    return out;
  }
  const selectorOf = (signature) => toHex(keccak256(signature).slice(0, 4));

  function splitTypes(types) {
    const out = [];
    let depth = 0, current = '';
    for (const ch of types) {
      if (ch === ',' && depth === 0) { out.push(current); current = ''; continue; }
      depth += (ch === '(') - (ch === ')');
      current += ch;
    }
    return current ? out.concat(current) : out;
  }
  const arrayOf = (type) => { // "T[3]" -> ["T", 3], "T[]" -> ["T", null]
    const open = type.lastIndexOf('[');
    return [type.slice(0, open), type.slice(open + 1, -1) === '' ? null : Number(type.slice(open + 1, -1))];
  };
  function isDynamic(type) {
    if (type === 'bytes' || type === 'string') return true;
    if (type.endsWith(']')) { const [base, n] = arrayOf(type); return n === null || isDynamic(base); }
    if (type.startsWith('(')) return splitTypes(type.slice(1, -1)).some(isDynamic);
    return false;
  }
  function headSize(type) {
    if (isDynamic(type)) return 32;
    if (type.endsWith(']')) { const [base, n] = arrayOf(type); return n * headSize(base); }
    if (type.startsWith('(')) return splitTypes(type.slice(1, -1)).reduce((n, t) => n + headSize(t), 0);
    return 32;
  }
  function word(data, at) {
    if (at + 32 > data.length) throw new Error('calldata is shorter than its types');
    let v = 0n;
    for (let i = 0; i < 32; i++) v = (v << 8n) | BigInt(data[at + i]);
    return v;
  }
  function decodeTuple(types, data, base) {
    let at = base;
    return types.map((type) => {
      const value = isDynamic(type) ? decodeAt(type, data, base + Number(word(data, at))) : decodeAt(type, data, at);
      at += headSize(type);
      return value;
    });
  }
  function decodeAt(type, data, at) {
    if (type.endsWith(']')) {
      const [base, n] = arrayOf(type);
      if (n !== null) return decodeTuple(new Array(n).fill(base), data, at);
      const length = Number(word(data, at));
      if (length > data.length) throw new Error('an array longer than its calldata');
      return decodeTuple(new Array(length).fill(base), data, at + 32);
    }
    if (type.startsWith('(')) return decodeTuple(splitTypes(type.slice(1, -1)), data, at);
    if (type === 'bytes' || type === 'string') {
      const length = Number(word(data, at));
      if (at + 32 + length > data.length) throw new Error('bytes longer than their calldata');
      const bytes = data.slice(at + 32, at + 32 + length);
      return type === 'string' ? new TextDecoder().decode(bytes) : toHex(bytes);
    }
    const value = word(data, at);
    if (type === 'address') return '0x' + value.toString(16).padStart(40, '0').slice(-40);
    if (type === 'bool') return value !== 0n;
    if (type.startsWith('uint')) return value.toString();
    if (type.startsWith('int')) { const bits = BigInt(type.slice(3) || 256); return BigInt.asIntN(Number(bits), value).toString(); }
    if (type.startsWith('bytes')) return toHex(data.slice(at, at + Number(type.slice(5))));
    throw new Error('a type this page does not decode: ' + type);
  }
  /** Values of ABI-encoded data: numbers as decimal strings, bytes as hex, addresses in lower case. */
  const decodeAbi = (types, data) => decodeTuple(types, typeof data === 'string' ? fromHex(data) : data, 0);

  const pad32 = (bytes) => concat(bytes, new Uint8Array((32 - (bytes.length % 32)) % 32));
  const uint = (n) => fromHex(BigInt(n).toString(16).padStart(64, '0'));
  const EXECUTE = 'execute(address,uint256,bytes)';
  const NEW_VOTE = 'newVote(bytes,string,bool,bool)';
  // What the page knows by itself, so that no document has to tell it: the DAOs of Curve, the chains, and the names
  // the Curve docs list the chains under. The same tables as in Python (voting/config.py, vote_trace/document.py,
  // vote_trace/names.py): a test holds them equal.
  const DAOS = {
    ownership: { agent: '0x40907540d8a6C65c637785e8f8B742ae6b0b9968', voting: '0xE478de485ad2fe566d49342Cbd03E49ed7DB3356' },
    parameter: { agent: '0x4eeb3ba4f221ca16ed4a0cc7254e2e32df948c5f', voting: '0xbcff8b0b9419b9a88c44546519b1e909cf330399' },
  };
  const CHAINS = {
    1: ['Ethereum', 'https://etherscan.io'], 10: ['Optimism', 'https://optimistic.etherscan.io'], 50: ['XDC', 'https://xdcscan.com'],
    56: ['BSC', 'https://bscscan.com'], 100: ['Gnosis', 'https://gnosisscan.io'], 130: ['Unichain', 'https://uniscan.xyz'],
    137: ['Polygon', 'https://polygonscan.com'], 143: ['Monad', 'https://monadscan.com'], 146: ['Sonic', 'https://sonicscan.org'],
    196: ['X Layer', 'https://www.oklink.com/x-layer/evm'], 239: ['TAC', 'https://explorer.tac.build'], 252: ['Fraxtal', 'https://fraxscan.com'],
    988: ['Stable', 'https://stablescan.xyz'], 999: ['HyperEVM', 'https://hyperevmscan.io'], 2222: ['Kava', 'https://kavascan.com'],
    4663: ['Robinhood', 'https://robinhoodchain.blockscout.com'], 5000: ['Mantle', 'https://mantlescan.xyz'], 5042: ['Arc', 'https://explorer.arc.io'],
    8453: ['Base', 'https://basescan.org'], 9745: ['Plasma', 'https://plasmascan.to'], 42161: ['Arbitrum', 'https://arbiscan.io'],
    42220: ['Celo', 'https://celoscan.io'], 42793: ['Etherlink', 'https://explorer.etherlink.com'], 43114: ['Avalanche', 'https://snowscan.xyz'],
    57073: ['Ink', 'https://explorer.inkonchain.com'], 98866: ['Plume', 'https://explorer.plume.org'], 167000: ['Taiko', 'https://taikoscan.io'],
    1313161554: ['Aurora', 'https://explorer.aurora.dev'],
  };
  const DOCS_CHAINS = { ethereum: 1, optimism: 10, xdc: 50, bsc: 56, gnosis: 100, xdai: 100, unichain: 130, polygon: 137, monad: 143, sonic: 146, 'x-layer': 196, tac: 239, fantom: 250, fraxtal: 252, stable: 988, hyperliquid: 999, moonbeam: 1284, kava: 2222, robinhood: 4663, mantle: 5000, arc: 5042, base: 8453, plasma: 9745, arbitrum: 42161, celo: 42220, etherlink: 42793, avalanche: 43114, ink: 57073, plume: 98866, taiko: 167000, aurora: 1313161554 };
  const chainOf = (id) => (CHAINS[id] ? { name: CHAINS[id][0], explorer: CHAINS[id][1] } : { name: 'chain ' + id, explorer: '' });
  // Code that runs a script of calls the way the voting contract does: every [target, length, calldata] after the
  // first four bytes is called in turn, and a failed call reverts with its reason. A simulation puts it in place of
  // the code of the voting contract, so the calls come from where they would. Assembly: tests/test_trace.py.
  const RUNNER = '0x60045b80361115603857803560601c816014013560e01c8083601801600037600060008260006000865af115603a579050016018016002565b005b3d600060003e3d6000fd';
  /** The script of an Aragon vote whose every action is `execute(target, value, calldata)` of the agent. */
  function buildScript(agent, actions) {
    const parts = [fromHex('00000001')];
    for (const action of actions) {
      const data = fromHex(action.data);
      const call = concat(fromHex(selectorOf(EXECUTE)), uint(BigInt(action.to)), uint(action.value || 0), uint(96), uint(data.length), pad32(data));
      parts.push(fromHex(agent), fromHex(call.length.toString(16).padStart(8, '0')), call);
    }
    return concat(...parts);
  }
  function newVoteCalldata(script, metadata) {
    const text = new TextEncoder().encode(metadata || '');
    const tail = pad32(script);
    return concat(fromHex(selectorOf(NEW_VOTE)), uint(128), uint(128 + 32 + tail.length), uint(0), uint(0), uint(script.length), tail, uint(text.length), pad32(text));
  }

  // ------------------------------------------------------------------ a script read with no simulation

  function toChecksum(address) {
    const lower = address.toLowerCase().replace(/^0x/, '');
    const hash = toHex(keccak256(lower)).slice(2);
    return '0x' + Array.from(lower, (ch, i) => (parseInt(hash[i], 16) >= 8 ? ch.toUpperCase() : ch)).join('');
  }
  const typesOf = (inputs) => inputs.map((i) => (i.type.startsWith('tuple') ? '(' + typesOf(i.components).join(',') + ')' + i.type.slice(5) : i.type));
  const checksummed = (value, type) => {
    if (Array.isArray(value)) {
      const inner = type.startsWith('(') && !type.endsWith(']') ? splitTypes(type.slice(1, -1)) : null;
      return value.map((v, i) => checksummed(v, inner ? inner[i] : arrayOf(type)[0]));
    }
    return type === 'address' ? toChecksum(value) : value;
  };
  /** The calls of an Aragon script of calls: [{to, data}]. */
  function parseScript(script) {
    const bytes = fromHex(script), calls = [];
    if (toHex(bytes.slice(0, 4)) !== '0x00000001') throw new Error('not a script of calls');
    for (let at = 4; at < bytes.length;) {
      const length = Number(BigInt(toHex(bytes.slice(at + 20, at + 24))));
      calls.push({ to: toChecksum(toHex(bytes.slice(at, at + 20))), data: toHex(bytes.slice(at + 24, at + 24 + length)) });
      at += 24 + length;
    }
    return calls;
  }
  /** What is known of functions, by selector: {signature, names, outputs}. Of `options`: signatures ({selector:
   *  "name(types)"}), functions ([{signature, names}]) and abi (entries of contracts); the later is believed first. */
  function knownFunctions(options) {
    const known = new Map();
    for (const [selector, signature] of Object.entries(options.signatures || {})) known.set(selector.toLowerCase(), { signature, names: [] });
    for (const f of options.functions || []) known.set(selectorOf(f.signature), f);
    for (const entry of options.abi || []) {
      if (entry.type !== 'function') continue;
      const signature = `${entry.name}(${typesOf(entry.inputs).join(',')})`;
      known.set(selectorOf(signature), { signature, names: entry.inputs.map((i) => i.name || ''), outputs: (entry.outputs || []).map((o) => ({ name: o.name || '', type: typesOf([o])[0] })) });
    }
    return known;
  }
  /** How the calls of contracts are read: `reader(options)(chain, to)` is what is known of the functions of one
   *  contract, its own verified ABI first (`options.contracts`: {"chain:address": entries}). The same signature has
   *  other argument names in another contract. */
  function reader(options) {
    const all = knownFunctions(options), own = new Map();
    return (chain, to) => {
      const key = chain + ':' + (to || '').toLowerCase(), abi = (options.contracts || {})[key];
      if (!abi) return all;
      if (!own.has(key)) own.set(key, new Map([...all, ...knownFunctions({ abi })]));
      return own.get(key);
    };
  }
  /** A call read from its calldata: {function, signature, args, returns}; null where no function is known for it. */
  function decodeCall(known, input, output) {
    const entry = known.get(input.slice(0, 10).toLowerCase());
    if (!entry || input.length < 10) return null;
    const at = entry.signature.indexOf('('), types = splitTypes(entry.signature.slice(at + 1, -1));
    const out = { function: entry.signature.slice(0, at), signature: entry.signature, args: null };
    const named = (list, values) => list.map((x, i) => ({ name: x.name, type: x.type, value: checksummed(values[i], x.type) }));
    try {
      out.args = named(types.map((type, i) => ({ name: (entry.names || [])[i] || '', type })), decodeAbi(types, fromHex(input).slice(4)));
    } catch (error) { return out; }
    if (output && output.length > 2 && (entry.outputs || []).length) {
      try { out.returns = named(entry.outputs, decodeAbi(entry.outputs.map((o) => o.type), output)); } catch (error) { /* not what the ABI tells: left as bytes */ }
    }
    return out;
  }
  const topicOf = (signature) => toHex(keccak256(signature));
  /** The events of ABI entries by their first topic. */
  function knownEvents(abi) {
    const events = new Map();
    for (const entry of abi || []) {
      if (entry.type !== 'event' || entry.anonymous) continue;
      const topic = topicOf(`${entry.name}(${typesOf(entry.inputs).join(',')})`);
      events.set(topic, (events.get(topic) || []).concat([entry]));
    }
    return events;
  }
  /** A log read by the event its first topic names: {event, signature, args}; null where none fits. */
  function decodeLog(events, log) {
    for (const entry of events.get((log.topics[0] || '').toLowerCase()) || []) {
      const indexed = entry.inputs.filter((i) => i.indexed), plain = entry.inputs.filter((i) => !i.indexed);
      if (indexed.length !== log.topics.length - 1) continue; // the same event with other arguments indexed: of another contract
      try {
        const values = new Map(), read = decodeAbi(typesOf(plain), log.data);
        plain.forEach((input, i) => values.set(input, read[i]));
        indexed.forEach((input, i) => {
          const type = typesOf([input])[0];
          values.set(input, /^(string|bytes)$|\]$|^\(/.test(type) ? log.topics[i + 1] : decodeAbi([type], log.topics[i + 1])[0]); // a dynamic value is indexed by its hash
        });
        return { event: entry.name, signature: `${entry.name}(${typesOf(entry.inputs).join(',')})`, args: entry.inputs.map((input) => {
          const type = typesOf([input])[0];
          return Object.assign({ name: input.name || '', type, value: checksummed(values.get(input), type) }, input.indexed ? { indexed: true } : {});
        }) };
      } catch (error) { /* another event with this topic */ }
    }
    return null;
  }
  /** A call as its calldata tells it, not simulated, with the call it hands on to another contract under it. */
  function scriptFrame(read, chain, from, to, input, value) {
    const out = { type: 'CALL', from, to, value: '0x' + BigInt(value || 0).toString(16), gas: '0x0', gasUsed: '0x0', input, output: '0x', simulated: false, calls: [] };
    const decoded = decodeCall(read(chain, to), input);
    if (!decoded) return out;
    out.decoded = decoded;
    const kinds = (decoded.args || []).map((a) => a.type).sort().join();
    if (kinds === 'address,bytes' || kinds === 'address,bytes,uint256') { // a call that hands calldata on to another contract
      const inner = decoded.args.find((a) => a.type === 'bytes').value, amount = decoded.args.find((a) => a.type === 'uint256');
      if (inner.length >= 10 && (inner.length - 10) % 64 === 0) out.carries = [scriptFrame(read, chain, to, decoded.args.find((a) => a.type === 'address').value, inner, amount ? amount.value : 0)];
    }
    return out;
  }
  /** The document of a vote from its script alone, with no node and no simulation: what the Script view shows.
   *  `options`: dao {name, agent, voting}; what names functions (`knownFunctions`); routes ({broadcaster: chain id})
   *  for broadcasters that serve one chain; vote_id, description, metadata, labels as they are known. */
  function fromScript(script, options) {
    const o = options || {}, read = reader(o);
    const agent = o.dao.agent.toLowerCase(), chains = { 1: chainOf(1) };
    const actions = parseScript(script).map((call) => {
      let to = call.to, data = call.data, value = '0';
      if (call.to.toLowerCase() === agent && call.data.slice(0, 10) === selectorOf(EXECUTE)) {
        const [target, amount, inner] = decodeAbi(['address', 'uint256', 'bytes'], fromHex(call.data).slice(4));
        to = toChecksum(target); value = amount; data = inner;
      }
      const action = { to, value, data, trace: scriptFrame(read, '1', o.dao.agent, to, data, value) };
      const args = (action.trace.decoded || {}).args || [];
      const messages = args.find((a) => a.type === MESSAGES);
      if (messages) {
        const named = args.find((a) => a.name.replace(/^_+|_+$/g, '') === 'chain_id' && a.type.startsWith('uint'));
        const chain = named ? Number(named.value) : (o.routes || {})[to.toLowerCase()] || null;
        if (chain) chains[chain] = chainOf(chain);
        action.broadcast = { chain, agent: '', calls: messages.value.map(([target, inner]) => scriptFrame(read, String(chain || ''), '', target, inner, 0)) };
      }
      return action;
    });
    const bytes = fromHex(script), created = o.vote_id !== null && o.vote_id !== undefined;
    return norm({
      schema: 2, dao: o.dao, description: o.description || '', vote_id: created ? o.vote_id : null, state: o.state || null, created: null, executed: o.executed || null,
      script: toHex(bytes), script_hash: toHex(keccak256(bytes)),
      new_vote: { to: o.dao.voting, metadata: o.metadata || '', data: toHex(newVoteCalldata(bytes, o.metadata || '')) },
      gasUsed: null, simulation: null, chains, labels: o.labels || {}, actions, unmatched: [],
    });
  }

  // ------------------------------------------------------------------ a vote as facts (schema 3)

  const lower = (address) => address.toLowerCase();
  /** The call a vote makes inside a traced execution: from the agent to the target, with this calldata. */
  function findCall(frame, from, to, input, used) {
    if (!used.has(frame) && frame.to && lower(frame.to) === lower(to) && lower(frame.from) === lower(from) && (frame.input || '0x').toLowerCase() === input.toLowerCase()) {
      used.add(frame);
      return frame;
    }
    for (const child of frame.calls || []) {
      const found = findCall(child, from, to, input, used);
      if (found) return found;
    }
    return null;
  }
  /** The view of a vote from its facts: the call that creates it (`new_vote`), read with what the document defines
   *  (`names`, `functions`, `routes`) and with what the reader found itself: `found` ({abi, contracts, labels,
   *  signatures}, see `lookup`). `debug`, the vote as its author wrote it, is kept as it is. Events and storage are
   *  there only where the vote was run: `ran` (see `run`). */
  function fromFacts(facts, found, ran) {
    const f = found || {};
    const dao = typeof facts.dao === 'string' ? (DAOS[facts.dao] && Object.assign({ name: facts.dao }, DAOS[facts.dao])) : facts.dao;
    if (!dao || !dao.agent || !dao.voting) throw new Error('A vote of a DAO this page does not know: ' + JSON.stringify(facts.dao));
    const data = fromHex(facts.new_vote.data);
    if (toHex(data.slice(0, 4)) !== selectorOf(NEW_VOTE)) throw new Error('new_vote.data is not a call of ' + NEW_VOTE);
    const [script, metadata] = decodeAbi(['bytes', 'string', 'bool', 'bool'], data.slice(4));
    const labels = {};
    const name = (chain, address, entry) => { const of = labels[chain] = labels[chain] || {}; (of[lower(address)] = of[lower(address)] || []).push(entry); };
    if (DAOS[dao.name]) for (const part of ['agent', 'voting']) name('1', dao[part], { name: `${part[0].toUpperCase()}${part.slice(1)} (${dao.name})`, source: 'label' });
    for (const [chain, names] of Object.entries(f.labels || {})) for (const [address, list] of Object.entries(names)) list.forEach((entry) => name(chain, address, entry));
    for (const [chain, names] of Object.entries(facts.names || {})) for (const [address, text] of Object.entries(names)) name(chain, address, { name: text, source: 'document' });
    const options = { dao, vote_id: facts.vote_id, state: facts.state, executed: facts.executed, description: facts.description, metadata,
      functions: facts.functions, abi: f.abi, contracts: f.contracts, signatures: f.signatures, routes: facts.routes, labels };
    const view = Object.assign(fromScript(script, options), {
      created: facts.created || null, new_vote: { to: facts.new_vote.to, metadata, data: facts.new_vote.data }, debug: facts.debug || '', facts });
    const events = knownEvents(f.abi);
    const logs = (list) => list.map((log) => { const decoded = decodeLog(events, log); return decoded ? Object.assign({}, log, { decoded }) : log; });
    if (ran) {
      const of = reader(options), used = new Set();
      let place = 0; // a node numbers a log by the calls its frame made before it: here, by its place in the whole execution
      const read = (frame) => {
        const mine = (frame.logs || []).slice().sort((x, y) => num(x.position) - num(y.position)), calls = [], emitted = [];
        const emit = (until) => { while (mine.length && num(mine[0].position) <= until) emitted.push(Object.assign({}, mine.shift(), { position: '0x' + (place++).toString(16) })); };
        (frame.calls || []).forEach((child, i) => { emit(i); calls.push(read(child)); });
        emit(Infinity);
        return Object.assign({}, frame, { input: frame.input || '0x', output: frame.output || '0x', decoded: decodeCall(of('1', frame.to), frame.input || '0x', frame.output) || undefined, logs: logs(emitted), calls });
      };
      for (const action of view.actions) {
        const made = findCall(ran.top, dao.agent, action.to, action.data, used);
        if (made) action.trace = Object.assign(read(made), { carries: action.trace.carries });
      }
      Object.assign(view, { simulation: { chain: 1, block: ran.block, timestamp: ran.timestamp }, gasUsed: ran.top.gasUsed, slots: ran.slots,
        ran: { tx: ran.tx || null, error: ran.top.error ? ran.top.revertReason || ran.top.error : '' } });
    }
    return view;
  }
  // ---- what the reader finds itself: names and ABIs. Only chain ids and addresses are sent.

  const DEPLOYMENTS = 'https://raw.githubusercontent.com/curvefi/docs/main/static/deployments.json';
  const SOURCIFY = 'https://sourcify.dev/server/v2/contract';
  const SIGNATURES = 'https://api.openchain.xyz/signature-database/v1/lookup';
  const UNNAMED = ['', 'Vyper_contract']; // what a verified source with no name is called
  const asked = new Map(); // url -> the JSON it gave, or null: asked once while the page lives
  const ask = (url) => {
    if (!asked.has(url)) asked.set(url, fetch(url).then((r) => (r.ok ? r.json() : null)).catch(() => null));
    return asked.get(url);
  };
  /** chain id -> address -> name, from the deployments list of the Curve documentation. */
  async function curveNames() {
    const out = {};
    const walk = (node, path, into) => {
      if (node && typeof node === 'object') for (const [key, value] of Object.entries(node)) walk(value, path.concat([key]), into);
      else if (typeof node === 'string' && /^0x[0-9a-fA-F]{40}$/.test(node) && !into[lower(node)]) into[lower(node)] = path.join('/');
    };
    for (const [chain, groups] of Object.entries((await ask(DEPLOYMENTS)) || {})) {
      if (DOCS_CHAINS[chain] && groups && typeof groups === 'object') walk(groups, [], out[DOCS_CHAINS[chain]] = out[DOCS_CHAINS[chain]] || {});
    }
    return out;
  }
  /** {name, abi} of a contract with a verified source, the ABI of what a proxy runs included. */
  async function verified(chain, address) {
    const of = (a) => ask(`${SOURCIFY}/${chain}/${a}?fields=abi,compilation,proxyResolution`);
    const body = (await of(address)) || {};
    const inside = await Promise.all((((body.proxyResolution || {}).implementations) || []).filter((i) => i.address).map((i) => of(i.address)));
    return { name: (body.compilation || {}).name || '', abi: (body.abi || []).concat(...inside.map((i) => (i || {}).abi || [])) };
  }
  /** What the reader finds for a view: {abi, contracts, labels, signatures, asked}. ABIs and names of the contracts that are
   *  called or emit (Sourcify), names of every address shown (Curve docs), and the signatures of the functions no
   *  ABI names (the signature database). `asked` counts the contracts: a view read again may show more of them. */
  async function lookup(view) {
    const targets = new Map(), shown = new Map();
    const note = (map, chain, address) => { if (chain && /^0x[0-9a-fA-F]{40}$/.test(address || '')) map.set(chain + ':' + lower(address), [String(chain), lower(address)]); };
    const values = (chain, value) => { if (Array.isArray(value)) value.forEach((v) => values(chain, v)); else if (typeof value === 'string') note(shown, chain, value); };
    const selectors = new Set();
    const visit = (frame, chain) => {
      note(targets, chain, frame.to); note(shown, chain, frame.from);
      if ((frame.input || '').length >= 10) selectors.add(frame.input.slice(0, 10).toLowerCase());
      for (const arg of ((frame.decoded || {}).args || []).concat((frame.decoded || {}).returns || [])) values(chain, arg.value);
      for (const log of frame.logs || []) { note(targets, chain, log.address); for (const arg of (log.decoded || {}).args || []) values(chain, arg.value); }
      for (const child of (frame.calls || []).concat(frame.carries || [])) visit(child, chain);
    };
    for (const action of view.actions) {
      visit(action.trace, '1');
      if (action.broadcast) action.broadcast.calls.forEach((call) => visit(call, String(action.broadcast.chain || '')));
    }
    for (const slot of view.slots || []) note(targets, '1', slot.address);
    const [curve, contracts] = await Promise.all([curveNames(), Promise.all(Array.from(targets.values()).map(([chain, address]) => verified(chain, address)))]);
    const labels = {}, abi = [], own = {};
    const name = (chain, address, entry) => { const of = labels[chain] = labels[chain] || {}; (of[address] = of[address] || []).push(entry); };
    for (const [chain, address] of new Map([...targets, ...shown]).values()) if ((curve[chain] || {})[address]) name(chain, address, { name: curve[chain][address], source: 'curve' });
    Array.from(targets.values()).forEach(([chain, address], i) => {
      abi.push(...contracts[i].abi);
      if (contracts[i].abi.length) own[chain + ':' + address] = contracts[i].abi;
      if (!UNNAMED.includes(contracts[i].name)) name(chain, address, { name: contracts[i].name, source: 'sourcify' });
    });
    const known = knownFunctions({ functions: (view.facts || {}).functions, abi });
    const unknown = Array.from(selectors).filter((s) => !known.has(s)).sort();
    const answer = unknown.length ? await ask(`${SIGNATURES}?filter=true&function=${unknown.join(',')}`) : null;
    const signatures = {};
    for (const [selector, list] of Object.entries(((answer || {}).result || {}).function || {})) if (list && list[0]) signatures[selector] = list[0].name;
    return { abi, contracts: own, labels, signatures, asked: targets.size };
  }

  // ---- a simulation on a node the reader names

  async function rpc(url, method, params) {
    const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params }) });
    const body = await response.json();
    if (body.error) throw new Error(`${method}: ${body.error.message || JSON.stringify(body.error)}`);
    return body.result;
  }
  /** What a vote does on Ethereum, asked of a node that traces calls: {block, timestamp, top, slots}; `top` is the
   *  frame of the whole execution as callTracer gives it, `slots` what ends with another value. A vote that was
   *  executed: its own transaction. Any other: its script, run from the voting contract after the voting time, on the
   *  latest block. Other chains are not run. */
  async function run(view, url) {
    const tracers = [{ tracer: 'callTracer', tracerConfig: { withLog: true } }, { tracer: 'prestateTracer', tracerConfig: { diffMode: true } }];
    const hex = (n) => '0x' + n.toString(16);
    if (view.executed && view.executed.tx) {
      const [top, diff] = await Promise.all(tracers.map((tracer) => rpc(url, 'debug_traceTransaction', [view.executed.tx, tracer])));
      return { tx: view.executed.tx, block: view.executed.block, timestamp: view.executed.timestamp || 0, top, slots: written(diff) };
    } else {
      const header = await rpc(url, 'eth_getBlockByNumber', ['latest', false]);
      const block = num(header.number), timestamp = num(header.timestamp);
      const period = num(await rpc(url, 'eth_call', [{ to: view.dao.voting, data: selectorOf('voteTime()') }, header.number])); // after the voting time, as the library simulates a vote
      const config = { stateOverrides: { [view.dao.voting]: { code: RUNNER } }, blockOverrides: { time: hex(timestamp + period), number: hex(block + Math.floor(period / 12)) } };
      const [top, diff] = await Promise.all(tracers.map((tracer) => rpc(url, 'debug_traceCall', [{ from: view.dao.agent, to: view.dao.voting, data: view.script }, header.number, Object.assign({}, config, tracer)])));
      return { block, timestamp, top, slots: written(diff) };
    }
  }
  /** The slots that end with another value, from what prestateTracer tells of a run (diffMode). */
  function written(diff) {
    const slots = [], word = (value) => '0x' + big(value).toString(16).padStart(64, '0');
    for (const address of new Set(Object.keys(diff.pre || {}).concat(Object.keys(diff.post || {})))) {
      const before = ((diff.pre || {})[address] || {}).storage || {}, after = ((diff.post || {})[address] || {}).storage || {};
      for (const slot of new Set(Object.keys(before).concat(Object.keys(after)))) {
        if (big(before[slot]) !== big(after[slot])) slots.push({ address: toChecksum(address), slot: word(slot), before: word(before[slot]), after: word(after[slot]) });
      }
    }
    return slots;
  }

  // ---- the simulator of Tenderly, in the reader's own account

  const TENDERLY = 'https://dashboard.tenderly.co';
  const TENDERLY_MAX = 16000; // its server refuses a longer address (measured 2026-12-22: 16 392 characters pass, 16 400 do not)
  /** Addresses that open Tenderly with the vote filled in: [{label, url}]. A vote that was executed: its transaction.
   *  Any other: its script as one call, run from the voting contract by RUNNER put in place of its code; where that
   *  makes too long an address, each action as the call of the voting contract that makes it, one apart from another.
   *  The form of the address is the one the dashboard reads; it is not a published interface. */
  function tenderly(view) {
    if (view.executed && view.executed.tx) return [{ label: 'the transaction', url: `${TENDERLY}/tx/mainnet/${view.executed.tx}` }];
    const link = (params) => `${TENDERLY}/simulator/new?${new URLSearchParams(Object.assign({ network: '1' }, params))}`;
    const voting = view.dao.voting.toLowerCase();
    const whole = link({ from: view.dao.agent, contractAddress: voting, rawFunctionInput: view.script, stateOverrides: JSON.stringify({ [voting]: { code: RUNNER } }) });
    if (whole.length <= TENDERLY_MAX) return [{ label: 'the whole vote', url: whole }];
    return parseScript(view.script).map((call, i) => ({ label: `action ${i + 1}`, url: link({ from: voting, contractAddress: call.to, rawFunctionInput: call.data }) }))
      .filter((one) => one.url.length <= TENDERLY_MAX);
  }

  // ------------------------------------------------------------------ the document

  const num = (v) => (v === null || v === undefined || v === '' ? 0 : Number(typeof v === 'string' && v.startsWith('0x') ? BigInt(v) : v));
  const big = (v) => { try { return BigInt(v || 0); } catch (e) { return 0n; } };

  function normFrame(frame) {
    if (frame.type && frame.input !== undefined) { // schema 2: a callTracer frame
      frame.calls = (frame.calls || []).map(normFrame);
      if (frame.carries) frame.carries = frame.carries.map(normFrame);
      return frame;
    }
    const out = { // schema 1
      type: (frame.kind || 'call').toUpperCase(), from: frame.from, to: frame.to, value: frame.value, gasUsed: frame.gas,
      input: frame.data, output: '0x', calls: (frame.calls || []).map(normFrame),
    };
    if (frame.failed) { out.error = 'execution reverted'; if (frame.revert) out.revertReason = frame.revert; }
    if (frame.function) out.decoded = { function: frame.function, signature: frame.signature, args: frame.args };
    if (frame.precompile) out.precompile = frame.precompile;
    if (frame.simulated === false) out.simulated = false;
    if (frame.carries) out.carries = frame.carries.map(normFrame);
    return out;
  }
  /** A document of any schema as the page reads it: schema 2. */
  function norm(doc) {
    if (doc?.script_matches !== undefined && !doc.schema) {
      throw new Error('This is a summary. Open the original trace JSON or its IPFS CID.');
    }
    if (doc && typeof doc.text === 'string' && !doc.actions) {
      throw new Error('This is only the vote description. Open the trace JSON or use the CID printed by vote-trace --pin vote.json.');
    }
    if (doc && doc.schema === 3 && doc.new_vote) return Object.assign(doc, fromFacts(Object.assign({}, doc)));
    if (!doc || !Array.isArray(doc.actions) || !doc.dao) throw new Error('Expected a vote: its facts, with dao and new_vote, or its trace, with dao and actions.');
    if (doc._norm) return doc;
    if (![1, 2].includes(doc.schema)) throw new Error('unknown trace schema: ' + doc.schema);
    doc.actions = (doc.actions || []).map((a) => Object.assign(a, {
      trace: normFrame(a.trace),
      broadcast: a.broadcast ? Object.assign(a.broadcast, { calls: a.broadcast.calls.map(normFrame) }) : undefined,
    }));
    doc.unmatched = (doc.unmatched || []).map(normFrame);
    if (doc.gasUsed === undefined) doc.gasUsed = doc.gas;
    for (const chain of Object.keys(doc.labels || {})) {
      for (const [address, names] of Object.entries(doc.labels[chain])) {
        if (typeof names === 'string') doc.labels[chain][address] = [{ name: names, source: 'label' }];
      }
    }
    doc._norm = true;
    return doc;
  }

  function walk(frame, visit, chain) {
    visit(frame, chain);
    for (const child of frame.calls || []) walk(child, visit, chain);
  }
  /** Every simulated call of a vote with its chain: the actions with all under them, then what broadcasts carry. */
  function frames(doc, visit) {
    for (const action of doc.actions) {
      walk(action.trace, visit, '1');
      if (action.broadcast) for (const call of action.broadcast.calls) walk(call, visit, String(action.broadcast.chain || '?'));
    }
  }

  /** How a vote stands: draft (not created), open, passed (can be executed), rejected or executed. */
  function status(doc, now) {
    if (doc.executed || (doc.state && doc.state.executed)) return 'executed';
    if (doc.vote_id === null || doc.vote_id === undefined) return 'draft';
    const s = doc.state;
    if (!s) return 'created';
    const end = s.start + (s.vote_time || 604800);
    if (s.open && (now || Date.now() / 1000) < end) return 'open';
    const yea = big(s.yea), nay = big(s.nay), unit = 10n ** 18n;
    const passes = yea * unit > big(s.support_required) * (yea + nay) && yea * unit > big(s.min_accept_quorum) * big(s.voting_power);
    return passes ? 'passed' : 'rejected';
  }

  /** What the list tells of a vote before its rows are drawn. */
  function head(doc, now) {
    norm(doc);
    const out = {
      key: doc.vote_id === null || doc.vote_id === undefined ? null : `${doc.dao.name}-${doc.vote_id}`,
      dao: doc.dao.name, vote_id: doc.vote_id, status: status(doc, now), description: doc.description || '',
      start: doc.state ? doc.state.start : null, actions: doc.actions.length, calls: 0, logs: 0, writes: 0, reverts: 0,
      chains: Object.keys(doc.chains || {}).map((id) => doc.chains[id].name || id), gasUsed: doc.gasUsed ? num(doc.gasUsed) : 0,
      executed: doc.executed || null,
    };
    frames(doc, (frame) => {
      out.calls += 1;
      out.logs += (frame.logs || []).length;
      out.writes += (frame.storage || []).length;
    });
    out.writes += (doc.slots || []).length;
    for (const action of doc.actions) {
      out.reverts += [action.trace].concat(action.broadcast ? action.broadcast.calls : []).filter((f) => f.error).length;
    }
    return out;
  }

  const same = (a, b) => JSON.stringify(a, (k, v) => (typeof v === 'string' && v.startsWith('0x') ? v.toLowerCase() : v)) ===
    JSON.stringify(b, (k, v) => (typeof v === 'string' && v.startsWith('0x') ? v.toLowerCase() : v));

  /** Re-derive what the page shows from what would be signed. Returns {ok, checks: [{ok, text}], rows}:
   *  the script is built again from the actions; the calldata of newVote from the script; and every row the script
   *  tells of (an action, a message of a broadcast, a call handed on) is decoded again from its calldata by its
   *  signature, whose hash must be the selector. */
  function verify(doc) {
    norm(doc);
    const checks = [];
    const check = (ok, text) => { checks.push({ ok: !!ok, text }); return ok; };
    let rows = 0;
    try {
      const script = buildScript(doc.dao.agent, doc.actions);
      check(toHex(script) === doc.script.toLowerCase(), 'the script is the actions listed, each as execute(target, value, calldata) of the agent');
      if (doc.script_hash) check(toHex(keccak256(script)) === doc.script_hash.toLowerCase(), 'the hash of the script is the one written in the document');
      if (doc.new_vote) {
        check(toHex(newVoteCalldata(fromHex(doc.script), doc.new_vote.metadata)) === doc.new_vote.data.toLowerCase(), 'the calldata of newVote carries this script and this metadata');
        check(doc.new_vote.to.toLowerCase() === doc.dao.voting.toLowerCase(), 'newVote goes to the voting contract of the DAO');
      }
      const row = (frame, where) => {
        rows += 1;
        const d = frame.decoded;
        if (!d || !d.args) return check(false, `${where}: not decoded, read its calldata`);
        const types = splitTypes(d.signature.slice(d.signature.indexOf('(') + 1, -1));
        let ok = selectorOf(d.signature) === frame.input.slice(0, 10).toLowerCase();
        try { ok = ok && same(decodeAbi(types, fromHex(frame.input).slice(4)), d.args.map((a) => a.value)); } catch (e) { ok = false; }
        if (!ok) check(false, `${where}: ${d.function} does not decode to the arguments shown`);
        const bytes = d.args.find((a) => a.type === 'bytes');
        const target = d.args.find((a) => a.type === 'address');
        for (const carried of frame.carries || []) {
          const fits = bytes && target && carried.input.toLowerCase() === bytes.value.toLowerCase() && carried.to.toLowerCase() === target.value.toLowerCase();
          if (!fits) check(false, `${where}: the call under ${d.function} is not the one its calldata hands on`);
          row(carried, where + ' › ' + (carried.decoded ? carried.decoded.function : 'call'));
        }
        return ok;
      };
      doc.actions.forEach((action, i) => {
        const where = `action ${i + 1}`;
        if (action.trace.input.toLowerCase() !== action.data.toLowerCase() || action.trace.to.toLowerCase() !== action.to.toLowerCase()) {
          check(false, `${where}: the row is not the call of the script`);
        }
        row(action.trace, where);
        if (action.broadcast) {
          const messages = ((action.trace.decoded || {}).args || []).find((a) => a.type === '(address,bytes)[]');
          const fits = messages && messages.value.length === action.broadcast.calls.length && action.broadcast.calls.every(
            (c, j) => c.to.toLowerCase() === messages.value[j][0].toLowerCase() && c.input.toLowerCase() === messages.value[j][1].toLowerCase());
          if (!fits) check(false, `${where}: the calls under the broadcast are not its messages`);
          action.broadcast.calls.forEach((call, j) => row(call, `${where}, message ${j + 1}`));
        }
      });
      if (checks.every((c) => c.ok)) check(true, `${rows} rows of the script decode again from their calldata to what is shown`);
    } catch (error) {
      check(false, 'the check itself failed: ' + error.message);
    }
    return { ok: checks.every((c) => c.ok), checks, rows };
  }

  /** What a vote leaves behind: per chain and contract, the slots that end with another value and the events. */
  function changes(doc) {
    norm(doc);
    const groups = new Map();
    frames(doc, (frame, chain) => {
      const group = (address) => {
        const key = chain + ':' + address.toLowerCase();
        if (!groups.has(key)) groups.set(key, { chain, address, slots: new Map(), logs: [] });
        return groups.get(key);
      };
      for (const write of frame.storage || []) {
        const slots = group(write.address).slots;
        const seen = slots.get(write.slot);
        slots.set(write.slot, seen ? Object.assign(seen, { after: write.after }) : Object.assign({}, write));
      }
      for (const log of frame.logs || []) group(log.address).logs.push(log);
    });
    for (const write of doc.slots || []) { // of a vote read from its facts: what its storage ends with, not which call wrote it
      const key = '1:' + lower(write.address);
      if (!groups.has(key)) groups.set(key, { chain: '1', address: write.address, slots: new Map(), logs: [] });
      groups.get(key).slots.set(write.slot, write);
    }
    return Array.from(groups.values()).map((g) => ({
      chain: g.chain, address: g.address, logs: g.logs, storage: Array.from(g.slots.values()).filter((s) => s.before !== s.after),
    })).filter((g) => g.storage.length || g.logs.length);
  }

  const namesOf = (doc, chain, address) => ((doc.labels || {})[chain] || {})[address.toLowerCase()] || ((doc.labels || {})['*'] || {})[address.toLowerCase()] || [];

  function splitCalls(frame) {
    let simulated = (frame.calls || []).slice();
    const carried = (frame.carries || []).map((c) => {
      const made = simulated.find((s) => s.to.toLowerCase() === c.to.toLowerCase() && s.input === c.input);
      if (!made) return c;
      simulated = simulated.filter((s) => s !== made); // the simulation made this very call: its row takes the outcome
      return Object.assign({}, made, { carries: c.carries });
    });
    return { carried, simulated };
  }

  /** The intent and effects of the vote for review. Use the original trace for replay. */
  function voteSummary(doc, result = verify(doc)) {
    const name = (chain, address) => namesOf(doc, chain, address)[0]?.name;
    function call(frame, chain, broadcast) {
      const { to, value, decoded, simulated } = frame;
      const { carried } = splitCalls(frame);
      const row = { to, name: name(chain, to), simulated, error: frame.error };
      if (big(value)) row.value = value;
      if (decoded?.args) {
        row.signature = decoded.signature;
        // Only omit bytes that verify() matched to an expanded call.
        row.args = decoded.args;
        if (result.ok && (carried.length || broadcast)) {
          const payload = decoded.args.find((a) => a.type === (broadcast ? MESSAGES : 'bytes'));
          row.args = decoded.args.filter((a) => a !== payload);
        }
      }
      if (!result.ok || !decoded?.args) row.input = frame.input;
      if (carried.length) row.carries = carried.map((child) => call(child, chain));
      if (broadcast) {
        const { chain, agent, note, calls } = broadcast;
        row.broadcast = { chain, agent, note, calls: calls.map((child) => call(child, chain)) };
      }
      return row;
    }

    const errors = [];
    frames(doc, (frame, chain) => {
      if (frame.error) errors.push({ chain, to: frame.to, signature: frame.decoded?.signature, reason: frame.revertReason || frame.error });
    });
    const summary = {
      dao: doc.dao, vote_id: doc.vote_id, status: status(doc), description: doc.description,
      script_hash: doc.script_hash, script_matches: result.ok, simulation: doc.simulation,
      actions: doc.actions.map((a) => call({ ...a.trace, value: a.value }, '1', a.broadcast)),
      changes: changes(doc).map(({ chain, address, storage, logs }) => ({
        chain, address, name: name(chain, address),
        storage: storage.map(({ address, ...write }) => write),
        logs: logs.map((log) => log.decoded?.args ? log.decoded : log),
      })),
    };
    if (!result.ok) {
      summary.script = doc.script;
      summary.failed_checks = result.checks.filter((check) => !check.ok).map((check) => check.text);
    }
    if (errors.length) summary.errors = errors;
    return summary;
  }

  // ------------------------------------------------------------------ text

  const group3 = (digits) => (digits.length > 4 ? digits.replace(/\B(?=(\d{3})+(?!\d))/g, '\u2009') : digits);
  const MAX256 = (1n << 256n) - 1n;
  /** A number as a row writes it: exact, and short where it is a round count of 1e18. */
  function compact(text) {
    const negative = text[0] === '-', digits = negative ? text.slice(1) : text, sign = negative ? '-' : '';
    if (digits.length >= 16) {
      const value = BigInt(digits);
      if (value === MAX256) return 'max uint256';
      if (value % 10n ** 12n === 0n) {
        const fraction = (value % 10n ** 18n / 10n ** 12n).toString().padStart(6, '0').replace(/0+$/, '');
        return sign + group3((value / 10n ** 18n).toString()) + (fraction ? '.' + fraction : '') + 'e18';
      }
    }
    return sign + group3(digits);
  }
  const scaled = (value, decimals) => {
    const unit = 10n ** BigInt(decimals), whole = value / unit, fraction = (value % unit).toString().padStart(decimals, '0').replace(/0+$/, '');
    return group3(whole.toString()) + (fraction ? '.' + fraction : '');
  };
  /** A share of 10**base as a percentage and in basis points: 2000000 of 1e10 is 0.02% · 2 bps. */
  const share = (value, base) => `${scaled(value, base - 2)}% · ${scaled(value, base - 4)} bps`;
  const duration = (seconds) => {
    const units = [['year', 31536000], ['day', 86400], ['hour', 3600], ['minute', 60]];
    for (const [name, size] of units) if (seconds >= size) { const n = seconds / size; return `${Number.isInteger(n) ? n : n.toFixed(2)} ${name}${n === 1 ? '' : 's'}`; }
    return seconds + ' seconds';
  };
  const utc = (seconds) => new Date(seconds * 1000).toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
  /** Other ways to read a number, for whoever clicks it. Hints, not claims: the page does not know the unit. */
  function readings(text) {
    const out = [], negative = text[0] === '-';
    const value = BigInt(negative ? text.slice(1) : text);
    if (negative) return out;
    out.push(['hex', '0x' + value.toString(16)]);
    if (value >= 10n ** 12n) out.push(['÷ 1e18', scaled(value, 18)]);
    if (value >= 10n ** 5n && value < 10n ** 30n) out.push(['÷ 1e6', scaled(value, 6)]);
    if (value >= 10n ** 7n && value < 10n ** 32n) out.push(['÷ 1e8', scaled(value, 8)]);
    if (value > 0n && value <= 10n ** 10n) out.push(['share of 1e10 (pool fee)', share(value, 10)]);
    if (value > 0n && value <= 10n ** 18n && value >= 10n ** 12n) out.push(['share of 1e18', share(value, 18)]);
    if (value >= 1400000000n && value <= 4102444800n) out.push(['as a time', utc(Number(value))]);
    if (value >= 60n && value <= 315360000n) out.push(['as seconds', duration(Number(value))]);
    return out;
  }
  const short = (address) => address.slice(0, 8) + '…' + address.slice(-4);
  const gasText = (gas) => (gas >= 1e6 ? (gas / 1e6).toFixed(3) + 'M' : gas.toLocaleString('en-US'));
  const count = (n, noun) => `${n} ${noun}${n === 1 ? '' : 's'}`;
  const wordValue = (hex) => { // a storage word: an address, a number, or itself
    const value = BigInt(hex);
    if (value >= 1n << 96n && value < 1n << 160n) return { type: 'address', value: '0x' + value.toString(16).padStart(40, '0') };
    if (value < 1n << 128n) return { type: 'uint256', value: value.toString() };
    return { type: 'bytes32', value: hex };
  };

  // ------------------------------------------------------------------ the page

  const SOURCES = ['label', 'curve', 'curve-api', 'token', 'sourcify', 'etherscan', 'blockscout', 'document'];
  const SOURCE_NAMES = { label: 'given in the script', curve: 'Curve docs (GitHub)', 'curve-api': 'Curve API', token: 'symbol on chain', sourcify: 'Sourcify', etherscan: 'Etherscan', blockscout: 'Blockscout', document: 'given in the document, not checked' };
  const READ_BY = { name: 'by its name', curve: 'Curve docs (GitHub)' }; // where the reading of a value comes from
  const BADGE = { CALL: 'call', DELEGATECALL: 'd·call', STATICCALL: 's·call', CREATE: 'create', CREATE2: 'create' };
  const MESSAGES = '(address,bytes)[]';
  const DEFAULTS = { view: 'trace', events: true, storage: true, statics: true, gas: true, senders: false, full: false, off: [] };

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === false || value === null || value === undefined) continue;
      if (key === 'class') el.className = value;
      else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
      else if (key === 'style') el.style.cssText = value;
      else el.setAttribute(key, value === true ? '' : value);
    }
    for (const kid of kids.flat(Infinity)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid);
    return el;
  }

  // ---- a document under a key: its IPFS hash (CID). Whoever has the key reads the document from a public gateway.

  // Public gateways come and go, and some refuse a page of another site. They are asked together and the first
  // that gives the bytes the key names is taken, so none of them is trusted and one that works is enough.
  const GATEWAYS = ['https://ipfs.filebase.io/ipfs/', 'https://gateway.pinata.cloud/ipfs/', 'https://gw.ipfs-lens.dev/ipfs/', 'https://ipfs.io/ipfs/', 'https://dweb.link/ipfs/'];
  const isKey = (text) => /^(Qm[1-9A-HJ-NP-Za-km-z]{44}|b[a-z2-7]{58,})$/.test(text);

  // Only take the CID from a pasted URL. Fetch through the configured gateways.
  function parseKey(text) {
    if (isKey(text)) return text;
    const link = /^(?:ipfs:(?:\/\/)?|https?:\/\/[^/\s?#]+\/ipfs\/)([^/\s?#]+)\/?(?:[?#].*)?$/i.exec(text);
    return link && isKey(link[1]) ? link[1] : null;
  }

  /** The sha-256 that a key names, where it names one of the bytes themselves (a raw CID, bafkrei…); else null:
   *  a key of another kind names a tree of blocks, which the page does not build. */
  function keyDigest(key) {
    if (key[0] !== 'b') return null;
    const alphabet = 'abcdefghijklmnopqrstuvwxyz234567', out = [];
    let bits = 0, held = 0;
    for (const letter of key.slice(1)) {
      const value = alphabet.indexOf(letter);
      if (value < 0) return null;
      bits = (bits << 5) | value; held += 5;
      if (held >= 8) { held -= 8; out.push((bits >> held) & 255); bits &= (1 << held) - 1; }
    }
    // version 1, raw bytes (0x55), sha2-256 (0x12) of 32 bytes
    return out.length >= 36 && out[0] === 1 && out[1] === 0x55 && out[2] === 0x12 && out[3] === 0x20 ? toHex(Uint8Array.from(out.slice(4, 36))) : null;
  }

  /** The document a key names, from the first gateway that gives it: {doc, json, checked, from}. `checked` tells that
   *  the bytes are those the key names; a gateway that gives other bytes is passed over. */
  async function fromKey(key, gateways) {
    const want = keyDigest(key);
    const ask = async (gateway) => {
      const host = new URL(gateway).host;
      try {
        const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 20000);
        const response = await fetch(gateway + key, { signal: stop.signal });
        const bytes = new Uint8Array(await response.arrayBuffer());
        clearTimeout(timer);
        if (!response.ok) throw new Error('HTTP ' + response.status);
        if (want && toHex(new Uint8Array(await root.crypto.subtle.digest('SHA-256', bytes))) !== want) throw new Error('gave other bytes than the key names');
        const json = new TextDecoder().decode(bytes);
        return { doc: JSON.parse(json), json, checked: Boolean(want), from: host };
      } catch (error) { throw new Error(host + ': ' + (error && error.message ? error.message : error)); }
    };
    try { return await Promise.any((gateways || GATEWAYS).map(ask)); } catch (all) {
      throw new Error('no gateway gave the document (' + (all.errors || [all]).map((e) => e.message).join('; ') + ')');
    }
  }

  function mount(el, votes, options) {
    options = options || {};
    let S = Object.assign({}, DEFAULTS);
    try { Object.assign(S, JSON.parse(localStorage.getItem('vote-trace') || '{}')); } catch (e) { /* no storage here */ }
    if (!['script', 'trace', 'changes'].includes(S.view)) S.view = 'trace';
    const save = () => { try { localStorage.setItem('vote-trace', JSON.stringify(S)); } catch (e) { /* no storage here */ } };
    const infos = [];
    let query = '', filter = 'all';

    const entries = votes.map((v, i) => {
      const entry = { doc: v.doc || null, src: v.src || null, name: v.name || '' };
      if (entry.doc) norm(entry.doc);
      entry.head = v.head || head(entry.doc);
      if (v.head) entry.head.status = status(v.head); // a list made earlier: the vote may have ended since
      entry.key = (v.key || entry.head.key || `vote-${i + 1}`).toLowerCase().replace(/[^a-z0-9]+/g, '-');
      return entry;
    });

    // ---- tokens: every value of a row can be clicked

    function tok(cls, text, info) {
      infos.push(info);
      return h('span', { class: 'tok ' + cls, 'data-i': infos.length - 1, 'data-a': info.kind === 'address' ? info.value.toLowerCase() : null, tabindex: 0, role: 'button' }, text);
    }
    const nameOf = (doc, chain, address) => (namesOf(doc, chain, address).find((n) => !S.off.includes(n.source)) || {}).name;
    function who(ctx, address, chain) {
      chain = chain || ctx.chain;
      if (!address) return h('span', { class: 'muted' }, '?');
      const name = nameOf(ctx.doc, chain, address);
      const plain = /^0x0{40}$/.test(address) ? 'address(0)' : S.full ? address : short(address);
      return tok(name ? 'who' : 'who raw', name || plain, { kind: 'address', value: address, chain, doc: ctx.doc });
    }
    function val(ctx, value, type, name, reading) {
      type = type || '';
      if (type === MESSAGES) return h('span', { class: 'muted' }, `[${count(value.length, 'call')} ↓]`);
      if (Array.isArray(value)) {
        const inner = type.startsWith('(') && !type.endsWith(']') ? splitTypes(type.slice(1, -1)) : null;
        const item = type.endsWith(']') ? arrayOf(type)[0] : '';
        const shown = value.slice(0, 6).map((v, i) => [i ? ', ' : '', val(ctx, v, inner ? inner[i] || '' : item)]);
        if (value.length > 6) shown.push(', ', tok('more', `+${value.length - 6} more`, { kind: 'json', value, type, name }));
        return ['[', shown, ']'];
      }
      if (typeof value === 'boolean') return h('span', { class: 'lit' }, String(value));
      if (type === 'address') return who(ctx, value);
      if (typeof value === 'string' && value.startsWith('0x') && (type.startsWith('bytes') || !type)) {
        const size = (value.length - 2) / 2;
        if (size === 4 || size > 12) return tok('hex', size > 12 ? `${value.slice(0, 10)}… ${size} bytes` : value, { kind: 'hex', value, type, name, doc: ctx.doc });
        return tok('hex plain', value, { kind: 'hex', value, type, name, doc: ctx.doc });
      }
      if (typeof value === 'string' && /^-?\d+$/.test(value)) {
        return [tok('num', compact(value), { kind: 'number', value, type, name, reading }), reading ? h('span', { class: 'means' }, ` (${reading.text})`) : ''];
      }
      const text = String(value);
      return tok('str', '"' + (text.length > 48 ? text.slice(0, 48) + '…' : text) + '"', { kind: 'string', value: text, type, name });
    }
    const args = (ctx, list, carried) => list.map((a, i) => [
      i ? ', ' : '', a.name ? [h('span', { class: 'arg' }, a.name), ' = '] : '',
      a.type === 'bytes' && carried ? h('span', { class: 'muted' }, '[call ↓]') : val(ctx, a.value, a.type, a.name, a.reading),
    ]);

    /** One call as a trace writes it: (who => whom).function(arguments) => (what it returned). */
    function callLine(ctx, frame, sender) {
      const out = [];
      const d = frame.decoded;
      const target = frame.precompile ? h('span', { class: 'muted' }, 'precompile') : who(ctx, frame.to);
      if (sender && frame.from) out.push('(', who(ctx, frame.from), h('span', { class: 'to' }, ' => '), target, ')');
      else out.push(target);
      const info = { kind: 'call', frame, doc: ctx.doc, chain: ctx.chain };
      if (frame.precompile) out.push('.', tok('fn', frame.precompile, info), '()');
      else if (frame.type && frame.type.startsWith('CREATE')) out.push('.', tok('fn', 'constructor', info), '(', h('span', { class: 'muted' }, `${(frame.input.length - 2) / 2} bytes of code`), ')');
      else if (!d) {
        const size = Math.max(0, (frame.input.length - 10) / 2);
        out.push('.', tok('fn unknown', frame.input.length >= 10 ? frame.input.slice(0, 10) : 'fallback', info), '(', size ? h('span', { class: 'muted' }, `${size} bytes`) : '', ')');
      } else if (!d.args) out.push('.', tok('fn', d.function, info), '(', h('span', { class: 'muted' }, 'not decoded'), ')');
      else out.push('.', tok('fn', d.function, info), '(', args(ctx, d.args, (frame.carries || []).length), ')');
      if (big(frame.value) > 0n) out.push(h('span', { class: 'arg' }, ' {value: '), val(ctx, big(frame.value).toString(), 'uint256', 'value'), h('span', { class: 'arg' }, '}'));
      if (frame.error) out.push(h('span', { class: 'to' }, ' => '), h('span', { class: 'err' }, 'revert' + (frame.revertReason ? ': ' + frame.revertReason : '')));
      else if (S.view === 'trace' && d && d.returns && d.returns.length) out.push(h('span', { class: 'to ret' }, ' => '), '(', args(ctx, d.returns), ')');
      return out;
    }
    const gasNote = (frame) => (S.gas && S.view === 'trace' && num(frame.gasUsed) ? h('span', { class: 'gas' }, gasText(num(frame.gasUsed)) + ' gas') : '');

    // ---- rows

    function row(cls, badge, depth, line, number, tag) {
      return h(tag || 'div', { class: 'row ' + cls },
        h('span', { class: 'meta' }, h('span', { class: 'n' }, number || ''), h('span', { class: 'op' }, badge || '')),
        h('span', { class: 'line', style: `--d:${depth}` }, h('span', { class: 'tw' }), line));
    }
    /** A row with rows under it, drawn when it is first opened. */
    function node(cls, badge, depth, line, kids, opts) {
      opts = opts || {};
      if (!kids) return row(cls, badge, depth, line, opts.number);
      const el = h('details', { class: 'node', id: opts.id || null }, row(cls, badge, depth, line, opts.number, 'summary'));
      el._build = () => { if (!el._built) { el._built = true; el.append(...[].concat(kids()).flat(Infinity).filter(Boolean)); } };
      el.addEventListener('toggle', () => { if (el.open) el._build(); if (opts.onopen && el.open) opts.onopen(el); });
      if (opts.open) { el._build(); el.open = true; el._default = true; }
      return el;
    }
    function expand(el, levels) {
      for (const d of el.querySelectorAll(':scope > details.node')) {
        const open = levels > 0 || (levels === 0 && d._default);
        if (open) d._build();
        d.open = open;
        if (d._built) expand(d, levels < 0 ? levels : levels - 1);
      }
    }

    const logRow = (ctx, log, depth) => {
      const d = log.decoded;
      const line = [who(ctx, log.address), '.', d
        ? [tok('ev', d.event, { kind: 'log', log, doc: ctx.doc, chain: ctx.chain }), '(', args(ctx, d.args), ')']
        : [tok('ev unknown', (log.topics[0] || 'anonymous').slice(0, 10), { kind: 'log', log, doc: ctx.doc, chain: ctx.chain }), '(', h('span', { class: 'muted' }, `${count(log.topics.length, 'topic')}, ${(log.data.length - 2) / 2} bytes`), ')']];
      return row('event', 'event', depth, line);
    };
    const slotName = (ctx, write) => {
      if (!write.var) return tok('hex', 'slot ' + (BigInt(write.slot) < 1n << 64n ? BigInt(write.slot).toString() : write.slot.slice(0, 10) + '…'), { kind: 'hex', value: write.slot, type: 'bytes32', name: 'slot' });
      return [h('span', { class: 'var' }, write.var), (write.keys || []).map((k) => ['[', val(ctx, k, k.length === 42 ? 'address' : /^\d+$/.test(k) ? 'uint256' : 'bytes32'), ']']), write.offset ? h('span', { class: 'muted' }, ' +' + write.offset) : ''];
    };
    const wordTok = (ctx, hex) => { const w = wordValue(hex); return val(ctx, w.value, w.type, 'storage word'); };
    const storeRow = (ctx, write, depth) => row('store', 'store', depth, [
      who(ctx, write.address), '.', slotName(ctx, write), ': ', wordTok(ctx, write.before), h('span', { class: 'to' }, ' → '), wordTok(ctx, write.after),
      tok('more', 'slot', { kind: 'slot', write, doc: ctx.doc, chain: ctx.chain }),
    ]);
    const effects = (ctx, frame, depth) => [
      S.events ? (frame.logs || []).map((l) => logRow(ctx, l, depth)) : [],
      S.storage ? (frame.storage || []).map((w) => storeRow(ctx, w, depth)) : [],
    ];
    const hasEffects = (frame) => (S.events && (frame.logs || []).length) || (S.storage && (frame.storage || []).length);
    const visible = (frame) => S.statics || frame.type !== 'STATICCALL';

    /** A call of the simulation with what it calls, emits and writes. */
    function inner(ctx, frame, depth) {
      const calls = frame.calls.filter(visible);
      const kids = calls.length || hasEffects(frame) ? () => [calls.map((c) => inner(ctx, c, depth + 1)), effects(ctx, frame, depth + 1)] : null;
      const type = frame.type || 'CALL';
      return node(type.toLowerCase() + (frame.error ? ' failed' : ''), BADGE[type] || type.toLowerCase(), depth, [callLine(ctx, frame, S.senders), gasNote(frame)], kids);
    }
    /** A call the script itself tells of, marked with its chain. Under it the calls it carries (`first`: those of a
     *  broadcast, on their chain), then, in the trace view, what the simulation made of it. */
    function first(ctx, frame, depth, number, firstKids) {
      const { carried, simulated } = splitCalls(frame);
      const trace = S.view === 'trace';
      const rest = trace ? simulated.filter(visible) : [];
      const own = (firstKids ? 1 : 0) + carried.length;
      const kids = own || rest.length || (trace && hasEffects(frame)) ? () => {
        const out = [firstKids ? firstKids() : [], carried.map((c) => first(ctx, c, depth + 1))];
        const deep = depth + (own ? 2 : 1);
        if (trace) {
          const more = () => [rest.map((c) => inner(ctx, c, deep)), effects(ctx, frame, deep)];
          if (own && (rest.length || hasEffects(frame))) {
            const parts = [rest.length ? count(rest.length, 'inner call') : '', S.events && (frame.logs || []).length ? count(frame.logs.length, 'event') : '',
              S.storage && (frame.storage || []).length ? count(frame.storage.length, 'slot') + ' written' : ''].filter(Boolean).join(', ');
            out.push(node('note', '', depth + 1, h('span', { class: 'muted' }, `simulated: ${parts}${num(frame.gasUsed) ? ', ' + gasText(num(frame.gasUsed)) + ' gas' : ''}`), more));
          } else out.push(more());
        }
        return out;
      } : null;
      const name = (ctx.doc.chains[ctx.chain] || {}).name || `chain ${ctx.chain}`;
      const cls = (ctx.chain === '1' ? 'eth' : 'there') + (frame.error ? ' failed' : '') + (frame.simulated === false && trace ? ' unsim' : '');
      return node(cls, name, depth, [callLine(ctx, frame, true), own ? '' : gasNote(frame)], kids, { number, open: own > 0 });
    }
    function actionRow(doc, action, number) {
      const ctx = { doc, chain: '1' };
      const b = action.broadcast;
      if (!b) return first(ctx, action.trace, 1, number);
      const there = { doc, chain: String(b.chain || '?') };
      return first(ctx, action.trace, 1, number, () => b.calls.map((c) => first(there, Object.assign({}, c, { from: c.from || b.agent || '' }), 2)));
    }
    function changeRows(doc) {
      const groups = changes(doc);
      if (!groups.length) return [row('note', '', 1, h('span', { class: 'muted' }, 'no storage written and no event: the vote was not simulated, or it changes nothing'))];
      return groups.map((g) => {
        const ctx = { doc, chain: g.chain };
        const name = (doc.chains[g.chain] || {}).name || `chain ${g.chain}`;
        const line = [who(ctx, g.address), h('span', { class: 'muted' }, ` ${[g.storage.length ? count(g.storage.length, 'slot') : '', g.logs.length ? count(g.logs.length, 'event') : ''].filter(Boolean).join(', ')}`)];
        return node(g.chain === '1' ? 'eth' : 'there', name, 1, line, () => [g.storage.map((w) => storeRow(ctx, w, 2)), g.logs.map((l) => logRow(ctx, l, 2))], { open: true });
      });
    }

    // ---- a vote

    const linked = (text) => text.split(/(https?:\/\/[^\s)\]]+)/g).map((part, i) => (i % 2 ? h('a', { href: part, rel: 'noopener' }, part) : part));
    const veCRV = (value) => { const n = Number(big(value) / 10n ** 15n) / 1000; return n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'k' : n.toFixed(0); };

    // Python as it is read: comments, strings and keywords told apart. Text only, nothing of it is run here.
    const PYTHON = /(#[^\n]*)|("""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|\b(def|return|if|not|raise|with|for|in|assert|import|from|as|and|or|else|elif|None|True|False)\b/g;
    function python(code) {
      const out = [];
      let at = 0;
      for (const m of code.matchAll(PYTHON)) {
        if (m.index > at) out.push(code.slice(at, m.index));
        out.push(h('span', { class: m[1] ? 'c' : m[2] ? 's' : 'k' }, m[0]));
        at = m.index + m[0].length;
      }
      out.push(code.slice(at));
      return out;
    }

    /** The vote as its author wrote it (`debug`): its calls in turn and what must hold between them. A button, and
     *  the panel it opens. The page shows the script and runs nothing; the rows above are read from the calldata,
     *  not from the script. */
    function debugPanel(doc, result) {
      const issue = !doc.debug ? 'This vote carries no script: it was not written as one.' : result.ok ? '' : 'The rows do not match the script of the vote: nothing more is shown of it.';
      const panel = h('div', { class: 'code', hidden: true });
      const button = h('button', {
        type: 'button', class: 'copy', disabled: Boolean(issue), 'aria-expanded': 'false',
        title: issue || 'The vote as its author wrote it: the calls it makes in turn, and the checks between them.',
        onclick: () => {
          if (!panel._built) {
            panel._built = true;
            panel.append(
              h('p', { class: 'muted' }, h('b', {}, 'The vote as it was written'), ' · a call that changes state is an action of the vote, every ', h('code', {}, 'assert'), ' a check its author ran · ', copyButton('copy', doc.debug)),
              h('pre', { tabindex: 0, 'aria-label': 'The script of the vote' }, python(doc.debug.trim())),
              h('p', { class: 'muted' }, 'This page runs none of it, and reads the rows from the calldata alone. To run the checks yourself and hold the calls of the script against the vote: ',
                h('code', {}, 'vote-trace <key or file> --check')));
          }
          panel.hidden = !panel.hidden;
          button.setAttribute('aria-expanded', String(!panel.hidden));
        },
      }, 'Script .py');
      return { button, panel };
    }

    function about(entry) {
      const doc = entry.doc, hd = entry.head, ctx = { doc, chain: '1' }, lines = [];
      const state = hd.status, s = doc.state;
      if (doc.description) lines.push(h('p', { class: 'text' }, linked(doc.description)));
      const facts = [];
      if (s) {
        const total = big(s.yea) + big(s.nay), power = big(s.voting_power) || 1n;
        facts.push(`for ${veCRV(s.yea)} veCRV (${(Number(big(s.yea) * 10000n / power) / 100).toFixed(1)}% of all), against ${veCRV(s.nay)}` + (total > 0n ? '' : ''));
        facts.push(`started ${utc(s.start)}`);
      }
      if (doc.created) facts.push(['created by ', who(ctx, doc.created.creator), ' in ', h('a', { href: `https://etherscan.io/tx/${doc.created.tx}` }, short(doc.created.tx))]);
      if (doc.executed) {
        const tx = doc.executed.tx;
        facts.push(['executed in ', h('a', { href: `https://etherscan.io/tx/${tx}` }, short(tx)), ' · ', h('a', { href: `https://dashboard.tenderly.co/tx/mainnet/${tx}` }, 'Tenderly'), ' · ', h('a', { href: `https://app.blocksec.com/explorer/tx/eth/${tx}` }, 'Phalcon')]);
      }
      if (doc.vote_id !== null && doc.vote_id !== undefined) facts.push(h('a', { href: `https://www.curve.finance/dao/ethereum/proposals/${doc.vote_id}-${doc.dao.name}` }, state === 'open' ? 'vote on curve.finance' : 'curve.finance'));
      if (facts.length) lines.push(h('p', {}, facts.map((f, i) => [i ? h('span', { class: 'muted' }, ' · ') : '', f])));

      if (entry.source) lines.push(h('p', { class: 'muted' }, 'opened by the key ', h('code', {}, entry.source.key), ` from ${entry.source.from} · `,
        entry.source.checked ? h('span', { class: 'ok' }, '✓ the document is the one the key names (sha-256)') : 'a key of this kind is not checked against the document here: the check of the rows below is what holds'));
      const result = verify(doc);
      const copy = copyButton('Copy JSON', () => JSON.stringify({ trace_cid: entry.source?.key, ...voteSummary(doc, result) }));
      copy.title = 'Copy a summary of the actions and their effects. Use the original trace for replay.';
      const hash = doc.script_hash || toHex(keccak256(fromHex(doc.script)));
      const on = (block) => `block ${group3(String(block))} of Ethereum`;
      const sim = doc.ran ? `run here on ${on(doc.simulation.block)}`
        : doc.simulation && doc.simulation.block ? `simulated on ${on(doc.simulation.block)}`
          : hd.calls > hd.actions ? 'simulated' : 'not simulated: read from the script alone';
      const debug = debugPanel(doc, result);
      lines.push(h('p', {},
        entry.looking ? h('span', { class: 'chip' }, 'reading the calls: asking Curve docs and Sourcify…')
          : tok(result.ok ? 'chip ok' : 'chip bad', result.ok ? '✓ rows match the script' : '✗ rows do not match the script', { kind: 'checks', result }),
        h('span', { class: 'muted' }, ' script '), tok('hex', hash.slice(0, 10) + '…' + hash.slice(-6), { kind: 'hex', value: doc.script, type: 'bytes', name: 'script of the vote, keccak ' + hash }),
        h('span', { class: 'muted' }, ` · ${sim} · `), copy,
        ' · ', debug.button));
      lines.push(debug.panel);
      if (doc.ran) {
        lines.push(h('p', {},
          doc.ran.error ? [h('span', { class: 'chip bad' }, '✗ the execution reverts: ' + doc.ran.error), ' '] : '',
          h('span', { class: 'muted' }, (doc.ran.tx ? 'the transaction that executed the vote, traced by the node' : 'the script, run from the voting contract after the voting time') + ' · Ethereum alone: the calls on other chains are read from the script')));
      } else if (doc.facts) lines.push(runBox(entry));
      const links = doc.executed ? [] : tenderly(doc); // an executed vote has the link beside its transaction
      if (links.length) lines.push(h('p', { class: 'muted' }, 'Tenderly, in your own account: ', links.map((one, i) => [i ? ' · ' : '', h('a', { href: one.url, target: '_blank', rel: 'noopener', title: 'Opens the simulator of Tenderly with this call filled in. The address carries the calldata to Tenderly.' }, one.label + ' ↗')]),
        links.length < doc.actions.length && links[0].label !== 'the whole vote' ? ' · the other actions are too long for an address' : ''));
      const noted = new Map(), unread = new Set(); // how each other chain was simulated, and which were only read from the script
      for (const { broadcast } of doc.actions) {
        if (!broadcast) continue;
        const name = (doc.chains[broadcast.chain] || {}).name || `chain ${broadcast.chain}`;
        if (broadcast.note) noted.set(broadcast.note, (noted.get(broadcast.note) || new Set()).add(name));
        else if (broadcast.calls.every((c) => c.simulated === false)) unread.add(name);
      }
      for (const [note, names] of noted) lines.push(h('p', { class: 'muted' }, (unread.size ? Array.from(names).join(', ') : 'other chains') + ': ' + note + '; the sender is the agent the library lists for the chain'));
      if (unread.size) lines.push(h('p', { class: 'muted' }, Array.from(unread).join(', ') + ': not simulated, read from the script alone'));

      if (state === 'draft' && doc.new_vote) lines.push(sendBox(entry, 'Create the vote', { to: doc.new_vote.to, data: doc.new_vote.data },
        [`newVote on `, who(ctx, doc.new_vote.to), doc.new_vote.metadata ? [' with the description ', h('code', {}, doc.new_vote.metadata)] : h('span', { class: 'err' }, ' with no description pinned (metadata is empty)')], result.ok, 'canCreateNewVote(address)',
        doc.new_vote.metadata ? '' : 'The description is not pinned: the vote would be created with no text.'));
      if (state === 'passed') lines.push(sendBox(entry, 'Execute the vote', { to: doc.dao.voting, data: selectorOf('executeVote(uint256)') + BigInt(doc.vote_id).toString(16).padStart(64, '0') },
        ['executeVote(', String(doc.vote_id), ') on ', who(ctx, doc.dao.voting), ': the vote passed, anyone can execute it'], result.ok));
      return h('div', { class: 'about' }, lines);
    }

    /** A vote opened from its facts is read again with what the page finds itself, and with a run made here. */
    async function read(entry) {
      const facts = entry.doc.facts;
      entry.looking = true;
      try {
        for (let asked = -1, i = 0; i < 3; i++) { // what a call hands on is known once the call is read: asked again
          const found = await lookup(entry.doc);
          entry.doc = fromFacts(facts, found, entry.ran);
          if (found.asked === asked) break;
          asked = found.asked;
        }
        entry.head = head(entry.doc);
      } finally { // whatever the lookups gave, the rows tell how they stand
        entry.looking = false;
        const el = nodes.find((n) => n._entry === entry);
        if (el) redraw(el);
      }
    }
    /** A node the reader names runs the vote: the calls, the events and the storage come from it, not from the document. */
    function runBox(entry) {
      const out = h('span', { class: 'sent muted' });
      const say = (text, cls) => { out.className = 'sent ' + (cls || 'muted'); out.textContent = text; };
      const field = h('input', { type: 'password', class: 'rpc', placeholder: 'RPC URL of an Ethereum node', 'aria-label': 'RPC URL of an Ethereum node that traces calls', autocomplete: 'off', spellcheck: 'false' });
      try { field.value = localStorage.getItem('vote-trace-rpc') || ''; } catch (e) { /* no storage here */ }
      const button = h('button', { type: 'button', class: 'plain', title: 'Simulate the vote on the node: every call it makes on Ethereum, the events and the storage.', onclick: async () => {
        const url = field.value.trim();
        if (!/^https?:\/\//.test(url)) return say('Give the RPC URL of a node first.', 'err');
        try { localStorage.setItem('vote-trace-rpc', url); } catch (e) { /* no storage here */ }
        button.disabled = true;
        say('running on the node…');
        try {
          entry.ran = await run(entry.doc, url);
          await read(entry);
        } catch (error) { button.disabled = false; say('The node did not run it: ' + error.message, 'err'); }
      } }, 'Run');
      return h('p', { class: 'send' }, button, field, h('span', { class: 'muted' }, 'a node with debug_traceCall (dRPC, your own, a paid plan elsewhere); the URL is kept in this browser alone'), out);
    }

    /** The call that creates or executes a vote: its calldata to copy, and a wallet to send it where the page has one. */
    function sendBox(entry, title, tx, what, verified, canCall, warning) {
      const out = h('span', { class: 'sent muted' });
      const say = (text, cls) => { out.className = 'sent ' + (cls || 'muted'); out.replaceChildren(...[].concat(text)); };
      const button = h('button', { type: 'button', class: 'act', onclick: async () => {
        const wallet = await provider();
        if (!wallet) return say('No wallet reaches this page here. Copy the calldata, or open the page from the library (vote-trace --page vote.json), where a browser wallet can sign.');
        if (button.dataset.armed !== '1') { button.dataset.armed = '1'; button.textContent = 'Send from the wallet'; return say(verified ? 'The wallet will ask to confirm one transaction on Ethereum.' + (warning ? ' ' + warning : '') : 'The rows do not match the script: do not send.', verified && !warning ? 'muted' : 'err'); }
        try {
          const [from] = await wallet.request({ method: 'eth_requestAccounts' });
          if (await wallet.request({ method: 'eth_chainId' }) !== '0x1') await wallet.request({ method: 'wallet_switchEthereumChain', params: [{ chainId: '0x1' }] });
          if (canCall) {
            const can = await wallet.request({ method: 'eth_call', params: [{ to: tx.to, data: selectorOf(canCall) + from.slice(2).toLowerCase().padStart(64, '0') }, 'latest'] });
            if (BigInt(can) === 0n) return say(`${short(from)} cannot create a vote now: not enough veCRV, or it created a vote in the last 12 hours.`, 'err');
          }
          say('Waiting for the wallet…');
          const hash = await wallet.request({ method: 'eth_sendTransaction', params: [{ from, to: tx.to, data: tx.data, value: '0x0' }] });
          button.disabled = true; button.textContent = title; // one click sends once
          say(['Sent: ', h('a', { href: `https://etherscan.io/tx/${hash}` }, hash)]);
        } catch (error) { say('Not sent: ' + (error && error.message ? error.message : error), 'err'); }
      } }, title + '…');
      return h('p', { class: 'send' }, button, copyButton('copy calldata', tx.data), h('span', { class: 'muted' }, ' '), what, ' ', out);
    }
    async function provider() {
      if (root.ethereum) return root.ethereum;
      return new Promise((resolve) => {
        let found = null;
        const on = (e) => { found = found || (e.detail && e.detail.provider); };
        root.addEventListener('eip6963:announceProvider', on);
        root.dispatchEvent(new Event('eip6963:requestProvider'));
        setTimeout(() => { root.removeEventListener('eip6963:announceProvider', on); resolve(found); }, 250);
      });
    }
    function copyButton(label, text) {
      const button = h('button', { type: 'button', class: 'copy', onclick: async (e) => {
        e.preventDefault(); e.stopPropagation();
        try { await navigator.clipboard.writeText(typeof text === 'function' ? text() : text); button.textContent = 'copied'; } catch (error) { button.textContent = 'copying is not allowed here'; }
        setTimeout(() => { button.textContent = label; }, 1500);
      } }, label);
      return button;
    }

    function voteRows(entry) {
      const doc = entry.doc;
      if (S.view === 'changes') return [about(entry), changeRows(doc)];
      const rows = doc.actions.map((a, i) => actionRow(doc, a, String(i + 1)));
      for (const frame of doc.unmatched || []) rows.push(inner({ doc, chain: '?' }, frame, 1));
      if (S.view === 'trace' && doc.gasUsed && num(doc.gasUsed)) rows.push(row('note', '', 1, h('span', { class: 'muted' }, `simulated: executeVote takes ${gasText(num(doc.gasUsed))} gas`)));
      return [about(entry), rows];
    }
    function voteNode(entry) {
      const hd = entry.head, id = hd.vote_id, voting = `Voting (${hd.dao})`;
      const call = id === null || id === undefined
        ? [h('span', { class: 'who' }, voting), '.', h('span', { class: 'fn' }, 'newVote'), '(', h('span', { class: 'arg' }, '_executionScript'), ' = ', h('span', { class: 'muted' }, `[${count(hd.actions, 'call')} ↓]`), ')']
        : [h('span', { class: 'who' }, voting), '.', h('span', { class: 'fn' }, 'executeVote'), '(', h('span', { class: 'arg' }, '_voteId'), ' = ', String(id), ')'];
      const chips = [h('span', { class: 'chip s-' + hd.status }, hd.status)];
      if (hd.chains.length > 1) chips.push(h('span', { class: 'chip' }, `${hd.chains.length - 1} other ${hd.chains.length === 2 ? 'chain' : 'chains'}`));
      if (hd.reverts) chips.push(h('span', { class: 'chip bad' }, count(hd.reverts, 'revert')));
      const facts = [hd.writes ? count(hd.writes, 'write') : '', hd.logs ? count(hd.logs, 'event') : '', hd.gasUsed ? gasText(hd.gasUsed) + ' gas' : ''].filter(Boolean).join(' · ');
      const text = [entry.name ? entry.name + ': ' : '', hd.description].join('');
      const line = [call, h('span', { class: 'tail' }, chips), facts ? h('span', { class: 'tail muted small' }, facts) : '',
        h('span', { class: 'tail muted', title: text }, text.length > 110 ? text.slice(0, 110) + '…' : text)];
      const kids = async (el) => {
        if (!entry.doc) {
          const waiting = row('note', '', 1, h('span', { class: 'muted' }, 'loading…'));
          el.append(waiting);
          try {
            entry.doc = norm(await (await fetch(entry.src)).json());
          } catch (error) {
            waiting.querySelector('.muted').textContent = 'the trace of this vote could not be loaded: ' + error.message;
            return;
          }
          waiting.remove();
        }
        if (entry.doc.facts) read(entry); // told before the rows are drawn: they say that the page still asks
        el.append(...voteRows(entry).flat(Infinity).filter(Boolean));
        mark(el);
      };
      const el = h('details', { class: 'node vote', id: entry.key, 'data-status': hd.status }, row('vote', 'vote', 0, line, '', 'summary'));
      el._entry = entry;
      el._build = () => { if (!el._built) { el._built = true; el._ready = kids(el); } return el._ready; };
      el.addEventListener('toggle', () => { if (el.open) el._build(); });
      return el;
    }
    const redraw = (el) => { if (el._built && el._entry.doc) { el.replaceChildren(el.firstElementChild, ...voteRows(el._entry).flat(Infinity).filter(Boolean)); mark(el); } };

    // ---- the frame of the page

    const list = h('div', { class: 'rows' });
    const nodes = entries.map(voteNode);
    list.append(...nodes);
    const pop = h('div', { class: 'pop', hidden: true });
    const hover = h('style'), pinned = h('style');
    const segment = (name, choices, get, set) => h('span', { class: 'seg', role: 'group', 'aria-label': name }, choices.map(([value, label, title]) =>
      h('button', { type: 'button', title: title || null, 'data-v': value, 'aria-pressed': String(get() === value), onclick: (e) => { set(value); for (const b of e.target.parentNode.children) b.setAttribute('aria-pressed', String(b.dataset.v === String(get()))); } }, label)));
    const toggle = (key, label, title) => h('label', { title: title || null }, h('input', { type: 'checkbox', id: 'vt-' + key, checked: S[key], onchange: (e) => { S[key] = e.target.checked; save(); nodes.forEach(redraw); } }), ' ' + label);
    const source = (name) => h('label', {}, h('input', { type: 'checkbox', id: 'vt-src-' + name, checked: !S.off.includes(name), onchange: (e) => { S.off = S.off.filter((s) => s !== name).concat(e.target.checked ? [] : [name]); save(); nodes.forEach(redraw); } }), ' ' + SOURCE_NAMES[name]);
    const statuses = Array.from(new Set(entries.map((e) => e.head.status)));
    const filters = [['all', 'all']].concat(statuses.length > 1 ? statuses.map((s) => [s, s]) : [], entries.some((e) => e.head.chains.length > 1) && entries.some((e) => e.head.chains.length < 2) ? [['x', 'cross-chain']] : []);
    const apply = () => {
      const q = query.trim().toLowerCase();
      let shown = 0;
      for (const el of nodes) {
        const hd = el._entry.head;
        const inFilter = filter === 'all' || (filter === 'x' ? hd.chains.length > 1 : hd.status === filter);
        const text = (el._entry.doc ? JSON.stringify(el._entry.doc) : JSON.stringify(hd) + el._entry.name).toLowerCase();
        el.hidden = !(inFilter && (!q || text.includes(q)));
        shown += el.hidden ? 0 : 1;
        mark(el);
      }
      empty.hidden = shown > 0;
    };
    function mark(el) {
      const q = query.trim().toLowerCase();
      for (const r of el.querySelectorAll('.row.hit')) r.classList.remove('hit');
      if (!q || el.hidden) return;
      for (const r of el.querySelectorAll('.row')) {
        if (!r.textContent.toLowerCase().includes(q) && !Array.from(r.querySelectorAll('[data-a]')).some((t) => t.dataset.a.includes(q))) continue;
        r.classList.add('hit');
        for (let p = r.parentNode; p && p !== el; p = p.parentNode) if (p.tagName === 'DETAILS') { p._build(); p.open = true; }
      }
    }
    const empty = h('p', { class: 'muted empty', hidden: true }, 'No vote matches.');
    const depthButton = (n, label, title) => h('button', { type: 'button', title, onclick: async () => {
      for (const el of nodes) if (el.open) { await el._build(); expand(el, n); }
    } }, label);
    const tools = h('div', { class: 'tools' },
      segment('View', [['script', 'Script', 'What the script of the vote says, with no simulation'], ['trace', 'Trace', 'Every call of the simulation, with events and storage'], ['changes', 'Changes', 'What the vote leaves behind: storage and events by contract']],
        () => S.view, (v) => { S.view = v; save(); nodes.forEach(redraw); }),
      h('input', { type: 'search', id: 'vt-q', placeholder: 'address, name or function', 'aria-label': 'Find in votes', oninput: (e) => { query = e.target.value; clearTimeout(apply.t); apply.t = setTimeout(apply, 200); } }),
      filters.length > 1 ? segment('Votes', filters, () => filter, (v) => { filter = v; apply(); }) : '',
      h('span', { class: 'seg', role: 'group', 'aria-label': 'Depth' }, depthButton(0, 'fold', 'Fold the open votes back'), depthButton(2, '2', 'Open two levels'), depthButton(3, '3', 'Open three levels'), depthButton(99, 'all', 'Open every row of the open votes')),
      h('details', { class: 'menu' }, h('summary', {}, 'Options'),
        h('div', { class: 'sheet' },
          h('b', {}, 'Rows'), toggle('events', 'events'), toggle('storage', 'storage writes'), toggle('statics', 'static calls'), toggle('gas', 'gas'),
          toggle('senders', 'sender of every call'), toggle('full', 'whole addresses'),
          h('b', {}, 'Names from'), SOURCES.map(source))));
    // ---- opening a vote: a document pasted or dropped, or the key of one

    const said = h('span', { class: 'muted small said' });
    const say = (text, cls) => { said.className = 'small said ' + (cls || 'muted'); said.textContent = text; };
    function add(doc, name, source) {
      const entry = { doc: norm(doc), src: null, name: name || '', source: source || null };
      entry.head = head(entry.doc);
      let key = source ? source.key : (entry.head.key || name || 'pasted').toLowerCase().replace(/[^a-z0-9]+/g, '-');
      while (nodes.some((n) => n.id === key)) key += '-x';
      entry.key = key;
      const node = voteNode(entry);
      entries.unshift(entry); nodes.unshift(node); list.prepend(node);
      node._build(); node.open = true;
      empty.hidden = true;
      if (node.scrollIntoView) node.scrollIntoView({ block: 'start' });
      return node;
    }
    async function openKey(key) {
      const have = nodes.find((n) => n.id === key);
      if (have) { await have._build(); have.open = true; return have; }
      say(`reading ${key} from IPFS…`);
      try {
        const found = await fromKey(key, options.gateways);
        const node = add(found.doc, '', { key, checked: found.checked, from: found.from });
        say('');
        if (root.history && root.location && root.location.hash.slice(1) !== key) root.history.replaceState(null, '', '#' + key); // the address is the one to pass on
        return node;
      } catch (error) { say(`${key}: ${error.message}`, 'err'); }
    }
    async function openText(text, name) {
      text = (text || '').trim();
      if (!text) return;
      const key = parseKey(text);
      if (key) return openKey(key);
      if (!text.startsWith('{')) return say('Enter a vote trace JSON, its CID or an IPFS link.', 'err');
      try {
        add(JSON.parse(text), name);
        box.value = '';
        say('Opened from the text: nothing left this page. To pass it on by a key: vote-trace --pin vote.json');
      } catch (error) { say(error.message, 'err'); }
    }
    const box = h('input', { type: 'text', id: 'vt-open', placeholder: 'Paste trace JSON, CID or IPFS link, or drop a file', 'aria-label': 'Open a vote', autocomplete: 'off', spellcheck: 'false',
      onpaste: (e) => { const text = e.clipboardData && e.clipboardData.getData('text'); if (text) { e.preventDefault(); box.value = text.length > 80 ? '' : text.trim(); openText(text); } },
      onkeydown: (e) => { if (e.key === 'Enter') openText(box.value); } });
    const file = h('input', { type: 'file', accept: '.json,application/json', hidden: true, 'aria-label': 'A document to open',
      onchange: async (e) => { for (const f of e.target.files) openText(await f.text(), f.name.replace(/\.json$/, '')); e.target.value = ''; } });
    const bar = options.open ? h('div', { class: 'tools open' }, box, h('button', { type: 'button', class: 'plain', onclick: () => openText(box.value) }, 'Open'),
      h('button', { type: 'button', class: 'plain', onclick: () => file.click() }, 'File…'), file, said) : '';
    if (options.open) {
      el.addEventListener('dragover', (e) => { e.preventDefault(); });
      el.addEventListener('drop', async (e) => { e.preventDefault(); for (const f of e.dataTransfer.files) openText(await f.text(), f.name.replace(/\.json$/, '')); });
    }
    el.classList.add('vt');
    el.replaceChildren(...[hover, pinned, bar, tools, h('div', { class: 'trace' }, list, empty), pop].filter(Boolean));

    // ---- clicking a value

    const line = (label, value) => h('div', { class: 'kv' }, h('span', { class: 'muted' }, label), h('span', {}, value));
    const blob = (text) => h('textarea', { class: 'blob', readonly: true, rows: Math.min(8, Math.ceil(text.length / 60)), 'aria-label': 'value' }, text);
    function explain(info) {
      if (info.kind === 'address') {
        const chain = (info.doc.chains[info.chain] || {}), names = namesOf(info.doc, info.chain, info.value), key = info.value.toLowerCase();
        const isPinned = pinned.textContent.includes(key);
        return [h('b', {}, (names.find((n) => !S.off.includes(n.source)) || {}).name || 'No name'),
          h('code', { class: 'full' }, info.value),
          line('chain', chain.name || info.chain),
          names.map((n) => line(SOURCE_NAMES[n.source] || n.source, [n.name, n.proxy ? h('span', { class: 'muted' }, ` behind ${n.proxy}`) : '', n.implementation ? h('span', { class: 'muted' }, ` · code at ${short(n.implementation)}`) : ''])),
          names.length ? '' : h('span', { class: 'muted' }, 'No source names this address: it may be an account, or its source is not verified.'),
          h('div', { class: 'acts' }, copyButton('copy', info.value),
            chain.explorer ? h('a', { href: `${chain.explorer}/address/${info.value}`, rel: 'noopener' }, 'open in the explorer') : '',
            h('button', { type: 'button', class: 'copy', onclick: () => { pinned.textContent = isPinned ? '' : `.vt .tok[data-a="${key}"]{background:var(--mark);box-shadow:0 0 0 2px var(--mark)}`; close(); } }, isPinned ? 'stop marking' : 'mark everywhere'))];
      }
      if (info.kind === 'number') {
        const r = info.reading;
        return [h('b', {}, (info.name ? info.name + ': ' : '') + (info.type || 'number')), h('code', { class: 'full' }, info.value),
          r ? line(READ_BY[r.source] || r.source, r.text + (r.base ? ` · as a share of ${r.base}` : '')) : '',
          readings(info.value).map(([label, value]) => line(label, value)), h('div', { class: 'acts' }, copyButton('copy', info.value))];
      }
      if (info.kind === 'hex') {
        const size = (info.value.length - 2) / 2;
        const text = size % 32 === 0 || size < 4 ? '' : (() => { try { const t = new TextDecoder('utf-8', { fatal: true }).decode(fromHex(info.value)); return /^[\x20-\x7e]+$/.test(t) ? t : ''; } catch (e) { return ''; } })();
        return [h('b', {}, (info.name ? info.name + ': ' : '') + (info.type || 'bytes') + `, ${count(size, 'byte')}`), blob(info.value), text ? line('as text', text) : '',
          size > 4 ? line('keccak', toHex(keccak256(fromHex(info.value)))) : '', h('div', { class: 'acts' }, copyButton('copy', info.value))];
      }
      if (info.kind === 'string' || info.kind === 'json') {
        const text = info.kind === 'json' ? JSON.stringify(info.value, null, 1) : info.value;
        return [h('b', {}, (info.name ? info.name + ': ' : '') + (info.type || 'text')), blob(text), h('div', { class: 'acts' }, copyButton('copy', text))];
      }
      if (info.kind === 'call') {
        const f = info.frame, d = f.decoded;
        return [h('b', {}, d ? d.signature : f.precompile || 'unknown function'),
          f.input.length >= 10 ? line('selector', f.input.slice(0, 10)) : '', line('kind', (f.type || 'CALL').toLowerCase() + (f.simulated === false ? ', told by the script and not simulated' : '')),
          line('from', f.from || '?'), line('to', f.to), num(f.gasUsed) ? line('gas used', num(f.gasUsed).toLocaleString('en-US')) : '',
          f.error ? line('ended', 'reverted' + (f.revertReason ? ': ' + f.revertReason : '')) : '',
          line('calldata', `${(f.input.length - 2) / 2} bytes${f.inputSize ? ' of ' + f.inputSize : ''}`), blob(f.input),
          f.output && f.output.length > 2 ? [line('returned', `${(f.output.length - 2) / 2} bytes`), blob(f.output)] : '',
          h('div', { class: 'acts' }, copyButton('copy calldata', f.input), copyButton('copy as JSON', JSON.stringify(f, null, 1)))];
      }
      if (info.kind === 'log') {
        const l = info.log;
        return [h('b', {}, l.decoded ? l.decoded.signature : 'event with no ABI'), line('emitted by', l.address),
          l.topics.map((t, i) => line('topic ' + i, t)), line('data', `${(l.data.length - 2) / 2} bytes`), l.data.length > 2 ? blob(l.data) : '',
          h('div', { class: 'acts' }, copyButton('copy as JSON', JSON.stringify(l, null, 1)))];
      }
      if (info.kind === 'slot') {
        const w = info.write;
        return [h('b', {}, 'Storage slot'), line('contract', w.address), line('slot', w.slot), line('before', w.before), line('after', w.after),
          w.var ? line('variable', w.var + (w.keys || []).map((k) => `[${k}]`).join('') + (w.offset ? ' +' + w.offset : '')) : h('span', { class: 'muted' }, 'No verified layout names this slot.'),
          h('div', { class: 'acts' }, copyButton('copy as JSON', JSON.stringify(w, null, 1)))];
      }
      if (info.kind === 'checks') {
        return [h('b', {}, info.result.ok ? 'The rows are what the script says' : 'The rows are not what the script says'),
          h('span', { class: 'muted' }, 'Checked in this browser, from the calldata that would be signed:'),
          info.result.checks.map((c) => h('div', { class: c.ok ? 'ok' : 'err' }, (c.ok ? '✓ ' : '✗ ') + c.text))];
      }
      return [];
    }
    const close = () => { pop.hidden = true; pop.replaceChildren(); };
    function open(target) {
      const info = infos[Number(target.dataset.i)];
      if (!info) return;
      pop.replaceChildren(h('button', { type: 'button', class: 'x', 'aria-label': 'Close', onclick: close }, '×'), ...explain(info).flat(Infinity).filter(Boolean));
      pop.hidden = false;
      const box = el.getBoundingClientRect(), at = target.getBoundingClientRect();
      const width = Math.min(460, box.width - 16);
      pop.style.width = width + 'px';
      pop.style.left = Math.max(8, Math.min(at.left - box.left, box.width - width - 8)) + 'px';
      pop.style.top = at.bottom - box.top + 6 + 'px';
    }
    el.addEventListener('click', (e) => {
      const target = e.target.closest && e.target.closest('.tok');
      if (target && el.contains(target)) { e.preventDefault(); e.stopPropagation(); return open(target); }
      if (!pop.hidden && !pop.contains(e.target)) close();
    });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') close();
      if ((e.key === 'Enter' || e.key === ' ') && e.target.classList && e.target.classList.contains('tok')) { e.preventDefault(); open(e.target); }
    });
    el.addEventListener('mouseover', (e) => {
      const key = e.target.dataset && e.target.dataset.a;
      hover.textContent = key ? `.vt .tok[data-a="${key}"]{background:var(--mark)}` : '';
    });

    const goto = async () => {
      const hash = root.location && root.location.hash ? decodeURIComponent(root.location.hash.slice(1)) : '';
      const target = hash ? nodes.find((n) => n.id === hash) : null;
      if (target) { await target._build(); target.open = true; if (target.scrollIntoView) target.scrollIntoView({ block: 'start' }); }
      else if (options.open) {
        const key = parseKey(hash);
        if (key) await openKey(key);
      }
    };
    root.addEventListener('hashchange', goto);
    if (nodes.length <= 3) nodes.forEach((n) => { n._build(); n.open = true; });
    goto();
    if (options.open && !nodes.length) { empty.hidden = false; empty.textContent = 'Paste the IPFS link or CID of a vote trace above, or drop a trace JSON file here.'; }
    return { entries, nodes, add, openKey, openText };
  }

  const api = { keccak256, selectorOf, decodeAbi, splitTypes, buildScript, newVoteCalldata, toHex, fromHex, toChecksum, parseScript, fromScript, norm, head, status, verify, changes, voteSummary, fromFacts, lookup, run, tenderly, RUNNER, DAOS, CHAINS, DOCS_CHAINS, compact, readings, isKey, parseKey, keyDigest, fromKey, mount };
  root.VoteTrace = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
