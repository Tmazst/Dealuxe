(function () {
    'use strict';
    const root = document.getElementById('live-broadcast');
    const transports = JSON.parse(root.dataset.transports || '["polling","websocket"]');
    const state = { payload: null, selections: {0: [], 1: []}, version: null, timer: null, handCounts: [null, null] };
    const socket = window.io ? io({transports, reconnection:true, reconnectionAttempts:Infinity}) : null;
    const $ = id => document.getElementById(id);
    const text = (id, value) => { const el=$(id); if(el) el.textContent=value == null ? '' : value; };
    const initials = name => String(name || 'P').split(/\s+/).slice(0,2).map(p=>p[0]).join('').toUpperCase();
    const escapeCard = card => {
        const value=String(card || ''); return {rank:value.slice(0,-1), suit:value.slice(-1)};
    };

    function cardElement(card, hidden, index, count, seat) {
        const el=document.createElement('div'); el.className='broadcast-card'+(hidden?' hidden':'');
        const middle=(count-1)/2, spread=Math.min(13, 64/Math.max(count,1)), offset=(index-middle)*spread;
        const rotation=(index-middle)*Math.min(5,22/Math.max(count,1));
        el.style.left=`calc(50% + ${offset}% - 7.5%)`; el.style.setProperty('--card-rotation', `${rotation}deg`);
        el.style.transform=`rotate(${rotation}deg)`;
        if (!hidden) { const parsed=escapeCard(card); if ('♥♦'.includes(parsed.suit)) el.classList.add('red'); el.innerHTML=`<span class="rank">${parsed.rank}</span><span class="suit">${parsed.suit}</span>`; }
        if ((state.selections[seat] || []).includes(index)) el.classList.add('selected');
        return el;
    }

    function renderHand(seat, player, payload) {
        const hand=$(`hand-${seat}`); hand.replaceChildren();
        const visible=payload.hands_visible && Array.isArray(payload.hands[seat]);
        const cards=visible ? payload.hands[seat] : Array.from({length:Math.min(Number(player.hand_count)||0,14)},()=>null);
        cards.forEach((card,index)=>hand.appendChild(cardElement(card,!visible,index,cards.length,seat)));
    }

    function renderPlayed(payload) {
        const area=$('played-cards'); area.replaceChildren();
        let cards=[];
        if (payload.exchange) {
            if (payload.exchange.attack_card) cards.push(payload.exchange.attack_card);
            cards=cards.concat(payload.exchange.defense_cards || payload.exchange.trail_cards || []);
        } else cards=payload.last_play || [];
        cards.slice(-3).forEach((card,index)=>area.appendChild(cardElement(card,false,index,Math.min(cards.length,3),-1)));
        if (state.version !== null && state.version !== payload.version) {
            const effect=$('effect-burst'); effect.className='effect-burst';
            if(payload.exchange && payload.exchange.kind==='trail') effect.classList.add('trail');
            if(payload.exchange && payload.exchange.outcome==='defended') effect.classList.add('defense');
            void effect.offsetWidth; effect.classList.add('active');
            sound(payload.settings.sound_enabled);
        }
        state.version=payload.version;
    }

    function animateDraw(seat) {
        const flight=document.createElement('div'); flight.className='draw-flight'+(seat===0?' to-top':'');
        document.querySelector('.broadcast-frame').appendChild(flight);
        flight.addEventListener('animationend',()=>flight.remove(),{once:true});
    }

    function sound(enabled) {
        if (!enabled) return;
        try { const C=window.AudioContext||window.webkitAudioContext, ctx=new C(), osc=ctx.createOscillator(), gain=ctx.createGain(); osc.frequency.value=180; gain.gain.setValueAtTime(.035,ctx.currentTime); gain.gain.exponentialRampToValueAtTime(.001,ctx.currentTime+.12); osc.connect(gain).connect(ctx.destination); osc.start(); osc.stop(ctx.currentTime+.12); } catch (_) {}
    }

    function showScene(name) {
        document.querySelectorAll('.scene').forEach(el=>el.classList.toggle('active',el.id===`scene-${name}`));
    }

    function renderUpcoming(tournament) {
        text('upcoming-name', tournament.name);
        text('upcoming-host', tournament.host);
        text('upcoming-joined', tournament.joined);
        text('upcoming-left', tournament.seats_left);
        const progress = $('upcoming-progress');
        progress.max = tournament.capacity;
        progress.value = tournament.joined;
        if (tournament.started) {
            text('upcoming-status', 'Waiting for players to start the match');
        } else if (tournament.seats_left === 0) {
            text('upcoming-status', 'Seats filled · awaiting tournament start');
        } else {
            text('upcoming-status', 'Registration open');
        }
    }

    function updateClock() {
        const deadline=state.payload && state.payload.turn_deadline; const clock=$('turn-clock');
        if (!deadline) { clock.textContent='--:--'; clock.classList.remove('danger'); return; }
        const left=Math.max(0,Math.ceil((new Date(deadline).getTime()-Date.now())/1000));
        clock.textContent=`${String(Math.floor(left/60)).padStart(2,'0')}:${String(left%60).padStart(2,'0')}`; clock.classList.toggle('danger',left<=15);
    }

    function render(payload) {
        if (state.payload?.match_id !== payload.match_id) {
            state.selections = {0: [], 1: []};
            state.handCounts = [null, null];
            state.version = null;
        }
        state.payload = payload;
        if (payload.upcoming_tournament) renderUpcoming(payload.upcoming_tournament);
        const players=payload.players || [{name:'Challenger'},{name:'Challenger'}];
        text('live-tournament',payload.tournament_name || 'uMshova Dealuxe Live');
        text('live-round',payload.round_name ? `${payload.round_name} · MATCH ${payload.match_number}` : 'STANDBY');
        players.forEach((player,seat)=>{ const count=Number(player.hand_count); if(state.handCounts[seat]!==null && count>state.handCounts[seat]) animateDraw(seat); state.handCounts[seat]=Number.isFinite(count)?count:null; text(`player-name-${seat}`,player.name); text(`player-cards-${seat}`,player.hand_count==null?'HAND HIDDEN':`${player.hand_count} CARDS REMAINING`); text(`player-score-${seat}`,player.score||0); text(`avatar-${seat}`,initials(player.name)); renderHand(seat,player,payload); });
        document.querySelectorAll('.player-zone').forEach((el,seat)=>el.classList.toggle('active',payload.turn_actor===seat));
        text('turn-banner',payload.turn_actor===0?`${players[0].name} TO PLAY`:payload.turn_actor===1?`${players[1].name} TO PLAY`:'MATCH CONTROL');
        text('phase-label',String(payload.phase||payload.status||'standby').replaceAll('_',' ').toUpperCase());
        const event=(payload.events||[]).at(-1); text('activity-text',event?event.text:'The live table is ready.');
        renderPlayed(payload); updateClock();
        const sponsor=payload.settings||{}; text('sponsor-name',sponsor.sponsor_name||'uMshova Dealuxe');
        const logo=$('sponsor-logo'); if(sponsor.sponsor_logo_url){logo.src=sponsor.sponsor_logo_url;logo.hidden=false}else{logo.hidden=true;logo.removeAttribute('src')}
        document.body.classList.toggle('animations-off',sponsor.animations_enabled===false);
        text('intro-player-0',players[0].name); text('intro-player-1',players[1].name); text('intro-round',payload.round_name||'TOURNAMENT MATCH');
        const winner=payload.winner_index==null?null:players[payload.winner_index]; text('winner-name',winner&&winner.name); text('champion-name',winner&&winner.name); text('championship-name',payload.tournament_name);
        showScene(payload.scene || 'standby');
    }

    async function refresh() {
        try { const response=await fetch('/api/live',{cache:'no-store',credentials:'same-origin'}); if(!response.ok) throw new Error(); render(await response.json()); }
        catch (_) { text('activity-text','Reconnecting to the live table…'); }
    }
    if(socket){ socket.on('connect',()=>{ $('connection-state').textContent='LIVE LINK'; $('connection-state').classList.add('online'); socket.emit('watch_live'); refresh(); }); socket.on('disconnect',()=>{$('connection-state').textContent='RECONNECTING';$('connection-state').classList.remove('online')}); socket.on('live_refresh',()=>setTimeout(refresh,100)); socket.on('live_selection',data=>{ if(!state.payload||data.room_code!==state.payload.room_code)return; state.selections[data.seat]=data.positions||[]; render(state.payload); }); }
    refresh(); setInterval(refresh,5000); state.timer=setInterval(updateClock,250);
    window.addEventListener('pagehide',()=>{if(socket){socket.emit('leave_live');socket.disconnect()} clearInterval(state.timer)});
}());
