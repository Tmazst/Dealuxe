import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import vm from 'node:vm';

export async function run(source) {
    const match = source.match(/async function beginCreateTournament\(\) \{[\s\S]*?\n        \}/);
    assert.ok(match, 'Shared create flow exists');
    for (const authenticated of [false,true]) {
        const calls = []; let opened = 0, focused = 0, cleaned = null;
        const window = {location:{href:'https://games.example.test/tournaments?filter=open&create=1#brackets'},
            history:{replaceState:(_state,_title,url) => {cleaned=url;}}};
        const context = vm.createContext({window,URL,
            fetch:async (url,options) => {calls.push([url,options]); return {ok:authenticated, json:async () => ({})};},
            openCreateModal:() => {opened++;},
            formatCreateBalance:() => 'Unavailable',
            createModal:{querySelector:() => ({})},
            document:{getElementById:() => ({focus:() => {focused++;}})}});
        await vm.runInContext(`(${match[0]})()`,context);
        assert.equal(calls.length,1);
        assert.equal(calls[0][0],'/api/auth/me');
        if (!authenticated) {
            assert.equal(window.location.href,'/login?next=%2Ftournaments%3Fcreate%3D1');
            assert.equal(opened,0,'Guests authenticate before seeing the creation form');
        } else {
            assert.equal(opened,1);
            assert.equal(focused,1);
            assert.equal(cleaned,'/tournaments?filter=open#brackets');
        }
    }

    const setup = source.slice(source.indexOf("const createModal = "), source.indexOf('function formatCreateBalance'));
    const submission = source.slice(source.indexOf('async function submitCreateTournament()'), source.indexOf('// ---------- Next match'));
    const storage = new Map();
    const requests = [];
    function openPage() {
        const nodes = new Map();
        const events = {};
        const window = {location:{}, addEventListener:(name, fn) => {events[name] = fn;}};
        const document = {
            getElementById(id) {
                if (!nodes.has(id)) nodes.set(id, {
                    value:{tournamentName:'Friday match', startingCardCount:'6', turnDuration:'300'}[id],
                    setAttribute(name, value) {this[name] = value;},
                    classList:{remove(){}},
                    addEventListener(name, fn) {this[name] = fn;},
                });
                return nodes.get(id);
            },
            querySelector:() => ({value:'seats_filled'}),
        };
        const context = vm.createContext({
            window,document,crypto:webcrypto,Uint8Array,paidEntryFee:{value:'5'},
            sessionStorage:{
                getItem:key => storage.get(key) ?? null,
                setItem:(key, value) => storage.set(key, value),
                removeItem:key => storage.delete(key),
            },
            fetch:(url, options) => new Promise((resolve, reject) => requests.push({url, options, resolve, reject})),
            alert() {},
        });
        vm.runInContext(setup + submission, context);
        return {nodes, events, window, submit:nodes.get('createSubmitBtn')};
    }

    let page = openPage();
    const first = page.submit.click();
    await page.submit.click();
    assert.equal(requests.length, 1, 'Only one request is sent while creation is pending');
    assert.equal(page.submit.disabled, true);
    assert.equal(page.submit['aria-busy'], 'true');
    assert.equal(page.nodes.get('createSubmitLoading').hidden, false);
    assert.equal(requests[0].url, '/api/tournaments/create');

    requests[0].reject(new Error('Connection lost'));
    await first;
    assert.equal(page.submit.disabled, false);
    assert.equal(page.nodes.get('createSubmitLoading').hidden, true);

    page = openPage();
    const retry = page.submit.click();
    assert.equal(requests[1].options.headers['Idempotency-Key'], requests[0].options.headers['Idempotency-Key']);
    requests[1].resolve({ok:true, status:200, json:async () => ({tournament:{id:5}})});
    await retry;
    assert.equal(page.window.location.href, '/tournaments/5');
    assert.equal(page.submit.disabled, true, 'Keep the button locked through navigation');
    await page.submit.click();
    assert.equal(requests.length, 2);
    page.events.pageshow({persisted:true});
    assert.equal(page.submit.disabled, false);
    assert.equal(page.nodes.get('createModal')['aria-hidden'], 'true');
    assert.equal(storage.size, 0, 'A successful attempt no longer applies to a new tournament');

    return {passed:true};
}
