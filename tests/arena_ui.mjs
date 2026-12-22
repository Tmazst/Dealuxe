import assert from 'node:assert/strict';
import vm from 'node:vm';

class Element {
    constructor() {
        this.children = [];
        this.dataset = {};
        this.listeners = {};
        this.attributes = new Map();
        this.classes = new Set();
        this.classList = {
            add: name => this.classes.add(name),
            remove: name => this.classes.delete(name),
            contains: name => this.classes.has(name),
            toggle: (name, value) => value ? this.classes.add(name) : this.classes.delete(name),
        };
        this.style = {setProperty() {}};
        this.textContent = '';
        this.hidden = false;
        this.paused = true;
    }

    set className(value) { this.classes = new Set(value.split(' ')); }
    get lastElementChild() { return this.children.at(-1); }
    offsetWidth = 40;
    offsetHeight = 56;
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(name, value) { this.attributes.set(name, value); }
    removeAttribute(name) { this.attributes.delete(name); }
    hasAttribute(name) { return this.attributes.has(name); }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    getBoundingClientRect() { return {left:20, top:20, width:40, height:56}; }
    animate() { return {finished:Promise.resolve()}; }
    remove() {}
}

export async function run(playerSource, broadcastSource, oggSupported = true, tournamentId = null, creditSource = null) {
    const nodes = new Map();
    const node = id => {
        if (!nodes.has(id)) nodes.set(id, new Element());
        return nodes.get(id);
    };
    const controls = ['left', 'select', 'right', 'play'].map(action => {
        const element = new Element();
        element.dataset.liveInput = action;
        return element;
    });
    node('live-player-controls').querySelectorAll = () => controls;
    if (tournamentId !== null) node('live-broadcast').dataset.tournamentId = String(tournamentId);
    node('draw-stack').querySelector = () => node('draw-card-back');
    node('arena-music').dataset.srcOgg = '/static/audio/teddy-bear.ogg';
    node('arena-music').dataset.srcMp3 = '/static/audio/teddy-bear-128k.mp3';
    node('arena-music').canPlayType = type => oggSupported && type.includes('ogg') ? 'probably' : '';
    const scenes = ['gameplay', 'intro', 'standby', 'upcoming', 'assigned', 'winner', 'championship']
        .map(name => Object.assign(node('scene-' + name), {id:'scene-' + name}));
    const inputEvents = {};
    const document = {
        body:new Element(), hidden:false, getElementById:node,
        createElement:() => new Element(),
        querySelectorAll:() => scenes,
        addEventListener(name, fn, capture) { (inputEvents[name] ||= []).push({fn, capture}); },
    };
    const soundNotes = [];
    let masterVolume;
    class AudioContext {
        state = 'suspended';
        currentTime = 0;
        destination = {};
        addEventListener() {}
        async resume() { this.state = 'running'; }
        createGain() {
            const gain = {value:1, setValueAtTime() {}, exponentialRampToValueAtTime() {}};
            return {gain, connect: output => {if (output === this.destination) masterVolume = gain;}, disconnect() {}};
        }
        createOscillator() {
            return {
                frequency:{setValueAtTime: frequency => soundNotes.push(frequency), exponentialRampToValueAtTime() {}},
                connect() {}, addEventListener() {}, start() {}, stop() {},
            };
        }
    }
    const window = {
        io:true, AudioContext, addEventListener() {}, location:{href:''},
        matchMedia: query => ({matches:query.includes('pointer')}),
    };
    const store = new Map();
    const storage = {getItem: key => store.get(key), setItem:(key, value) => store.set(key, value)};
    const timeouts = new Map();
    let timeoutId = 0;
    const intervals = {};
    const paths = [];
    const socket = {connected:true, on() {}, timeout(){return this;}, volatile:{emit() {}},
        emit(event, _data, callback) {
            if (event === 'reconnect_to_room') callback(null, {ok:true});
        }};
    const state = {
        room_code:'ARENA1', match_id:1, scene:'gameplay', phase:'ATTACK', status:'in_progress', turn_actor:0,
        settings:{animations_enabled:true,sound_enabled:false},
        players:[
            {name:'Lwazi', hand_count:2, avatar_url:'/api/tournaments/1/players/1/profile-image?v=profile.jpg',
                credit:{credit_points:123.45, credit_rank:{slug:'gold'}}},
            {name:'Sibusiso', hand_count:2, credit:{credit_points:50, credit_rank:{slug:'silver'}}},
        ],
        hands:[[], []], hands_visible:false,
        player_seat:0, player:{seat:0, hand:['K♥','Q♥'], turn_token:'turn-1'},
    };
    let next = state;
    const context = vm.createContext({window, document, navigator:{}, localStorage:storage, io:() => socket,
        fetch:async (path, options = {}) => {
            paths.push(path);
            if (options.method === 'POST') return {ok:true, json:async () => ({room_code:'PLAY1'})};
            return {ok:true, json:async () => next};
        },
        setInterval:(fn, delay) => {intervals[delay] = fn;},
        setTimeout:(fn, delay) => {timeouts.set(++timeoutId, {fn, delay}); return timeoutId;},
        clearTimeout:id => timeouts.delete(id), clearInterval() {},
    });
    if (creditSource) vm.runInContext(creditSource, context);
    vm.runInContext(playerSource, context);
    vm.runInContext(broadcastSource, context);
    const refresh = intervals[5000];
    await refresh();
    assert.equal(node('arena-music').src, undefined, 'Music is not requested before audio unlock');
    assert.equal(paths.at(-1), '/api/arena/player' + (tournamentId === null ? '' : `?tournament_id=${tournamentId}`));
    assert.equal(node('player-name-1').textContent, 'Lwazi', 'Seat zero is at the bottom');
    if (creditSource) {
        assert.equal(node('player-credit-1').lastElementChild.attributes.get('aria-label'), 'Gold rank, 123.45 points');
        assert.equal(node('player-credit-0').lastElementChild.attributes.get('aria-label'), 'Silver rank, 50 points');
    }
    assert.equal(node('avatar-image-1').src, '/api/tournaments/1/players/1/profile-image?v=profile.jpg');
    assert.equal(node('avatar-fallback-1').hidden, false, 'Initials remain until the image loads');
    node('avatar-image-1').onload();
    assert.equal(node('avatar-image-1').hidden, false);
    assert.equal(node('avatar-fallback-1').hidden, true);
    node('avatar-image-1').onerror();
    assert.equal(node('avatar-image-1').hidden, true, 'A failed image restores initials');
    assert.equal(node('avatar-fallback-1').hidden, false);
    assert.equal(node('avatar-fallback-0').textContent, 'S');
    assert.equal(node('hand-0').lastElementChild.attributes.get('aria-label'), 'Face-down card');
    assert.equal(node('hand-1').lastElementChild.attributes.get('aria-label'), 'Q♥');
    assert.equal(node('player-label-1').textContent, 'YOU');
    assert.equal(node('arena-standard-game-link').href, '/game/ARENA1');
    assert.equal(node('arena-player-bracket-link').href, '/tournaments/1/bracket');
    assert.ok(!node('hand-1').children.some(card => card.classList.contains('live-cursor')));

    const key = value => {
        const event = {key:value, target:{closest:() => null}, preventDefault() {}};
        for (const {fn} of inputEvents.keydown.slice().sort((a,b) => Number(Boolean(b.capture)) - Number(Boolean(a.capture)))) fn(event);
    };
    key('ArrowRight');
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(masterVolume.value, 2.5);
    assert.equal(node('live-audio-unlock').textContent, 'Mute sound');
    assert.equal(node('arena-music').volume, 0.12);
    assert.equal(node('arena-music').src, oggSupported
        ? '/static/audio/teddy-bear.ogg' : '/static/audio/teddy-bear-128k.mp3');
    assert.equal(node('arena-music').paused, false);
    const focused = node('hand-1').lastElementChild;
    assert.ok(focused.classList.contains('live-cursor'));
    assert.ok(!focused.classList.contains('selected'));
    key(' ');
    assert.ok(focused.classList.contains('selected'));
    [...timeouts.values()].find(timer => timer.delay === 2500).fn();
    assert.ok(!focused.classList.contains('live-cursor'));
    assert.ok(focused.classList.contains('selected'), 'Focus timeout preserves card selection');
    assert.equal(node('draw-feedback').hidden, true);

    next = {...state, players:[{...state.players[0], hand_count:3}, state.players[1]],
        player:{...state.player, hand:['K♥','Q♥','2♣'], turn_token:'turn-2'},
        table_move:{id:1, action:'draw', seat:0, drew_card:true}};
    await refresh();
    assert.equal(node('draw-feedback').textContent, 'You drew a card');
    assert.ok(node('draw-stack').classList.contains('draw-feedback-active'));
    assert.ok(node('hand-1').lastElementChild.classList.contains('just-drawn'));
    assert.ok(document.body.lastElementChild.classList.contains('card-flight'));
    assert.deepEqual(soundNotes, [420, 690], 'Draw plays with arena audio on by default');
    await refresh();
    assert.equal(soundNotes.length, 2, 'The same draw plays only once');
    await node('live-audio-unlock').listeners.click({detail:0});
    assert.equal(masterVolume.value, 0);
    assert.equal(store.get('umshova:arena-muted'), '1');
    assert.equal(node('arena-music').paused, true);
    next = {...next, table_move:{id:2, action:'draw', seat:0, drew_card:true}};
    await refresh();
    assert.equal(soundNotes.length, 2, 'Muted draw still has visual feedback');
    await node('live-audio-unlock').listeners.click({detail:0});
    assert.equal(masterVolume.value, 2.5);
    assert.equal(node('arena-music').paused, false);
    [...timeouts.values()].find(timer => timer.delay === 1450).fn();
    next = {...next, table_move:{id:3, action:'draw', seat:0, drew_card:false}};
    const previousNotes = soundNotes.length;
    await refresh();
    assert.equal(soundNotes.length, previousNotes, 'An empty draw pile makes no draw cue');
    assert.equal(node('draw-feedback').hidden, true);

    next = {...state, match_id:2, room_code:'ARENA2', player_seat:1,
        player:{seat:1,hand:['3♣'],turn_token:null}};
    await refresh();
    assert.equal(node('player-name-1').textContent, 'Sibusiso', 'Seat one is also at the bottom');
    if (creditSource) {
        assert.equal(node('player-credit-1').lastElementChild.attributes.get('aria-label'), 'Silver rank, 50 points');
        assert.equal(node('player-credit-0').lastElementChild.attributes.get('aria-label'), 'Gold rank, 123.45 points');
    }
    assert.equal(node('draw-feedback').hidden, true);
    next = {settings:state.settings, scene:'assigned', assignment:{
        name:'Evening tournament', tournament_id:2, match_id:9, opponent:'Lwazi',
        arena_url:'/arena?tournament_id=2', bracket_url:'/tournaments/2/bracket',
    }};
    await refresh();
    assert.ok(node('scene-assigned').classList.contains('active'));
    assert.equal(node('assigned-bracket').href, '/tournaments/2/bracket');
    assert.equal(node('live-player-controls').hidden, true);
    next = {...state, tournament_id:2, room_code:'PLAY1'};
    await node('assigned-start-arena').listeners.click();
    assert.ok(paths.includes('/api/tournaments/2/matches/9/start'));
    assert.equal(node('assigned-start-arena').disabled, false);
    assert.ok(node('scene-gameplay').classList.contains('active'));
    return {passed:true};
}
