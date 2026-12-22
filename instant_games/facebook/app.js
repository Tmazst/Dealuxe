(function () {
  'use strict';
  const API_ORIGIN = String(
    (window.UMSHOVA_CONFIG && window.UMSHOVA_CONFIG.apiOrigin) || window.location.origin
  ).replace(/\/$/, '');
  let platformSessionToken = null;
  let activeMatch = null;
  let changingView = false;
  let renewingTicket = false;
  const stagingTest = window.location.origin === API_ORIGIN &&
    window.location.hostname === 'staging.umshova.games' &&
    new URLSearchParams(window.location.search).get('staging_test') === '1';
  const panels = ['loading', 'registration', 'linking', 'error', 'lobby', 'game', 'staging-test'];
  const byId = id => document.getElementById(id);
  const show = name => {
    panels.forEach(panel => { byId(panel + '-panel').hidden = panel !== name; });
    document.querySelector('.shell').classList.toggle('game-active', name === 'game');
  };
  const setProgress = value => {
    byId('loading-progress').value = value;
    if (window.FBInstant) FBInstant.setLoadingProgress(value);
  };
  const setStatus = message => { byId('status').textContent = message; };

  async function platformRequest(path, options) {
    const requestOptions = Object.assign({}, options || {});
    requestOptions.cache = 'no-store';
    requestOptions.headers = Object.assign({}, requestOptions.headers || {}, {
      'Authorization': 'Bearer ' + platformSessionToken,
    });
    const response = await fetch(API_ORIGIN + path, requestOptions);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'The free-play lobby is unavailable');
    return result;
  }

  const iconPaths = {
    trophy: ['M8 3h8v6a4 4 0 0 1-8 0V3Z', 'M8 5H4v2a4 4 0 0 0 4 4M16 5h4v2a4 4 0 0 1-4 4M12 13v5m-5 3h10m-8-3h6v3'],
    players: ['M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm13 10v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75'],
    level: ['M3 17h4v4H3zm7-6h4v10h-4zm7-8h4v18h-4z'],
    cards: ['M5 5h10a2 2 0 0 1 2 2v13H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Zm12 1h2a2 2 0 0 1 2 2v10M7 12l3-4 3 4-3 4-3-4Z'],
    match: ['M8 3H4v6h4m-4-3h7v12H4m0-3v6h4m7-12h5v6h-5m-4-3h4'],
    play: ['M6 4l14 8-14 8V4Z'],
    join: ['M12 5v14M5 12h14'],
    check: ['M5 12l4 4L19 6'],
    clock: ['M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 4v5l3 2'],
  };

  function tournamentIcon(name) {
    const namespace = 'http://www.w3.org/2000/svg';
    const icon = document.createElementNS(namespace, 'svg');
    icon.setAttribute('viewBox', '0 0 24 24');
    icon.setAttribute('aria-hidden', 'true');
    icon.setAttribute('focusable', 'false');
    icon.setAttribute('fill', 'none');
    icon.setAttribute('stroke', 'currentColor');
    icon.setAttribute('stroke-width', '1.8');
    icon.setAttribute('stroke-linecap', 'round');
    icon.setAttribute('stroke-linejoin', 'round');
    icon.classList.add('tournament-icon');
    iconPaths[name].forEach(value => {
      const path = document.createElementNS(namespace, 'path');
      path.setAttribute('d', value);
      icon.appendChild(path);
    });
    return icon;
  }

  function tournamentMetric(iconName, label, value) {
    const metric = document.createElement('div');
    metric.className = 'tournament-metric';
    const number = document.createElement('strong');
    number.textContent = value;
    const caption = document.createElement('span');
    caption.textContent = label;
    metric.append(tournamentIcon(iconName), number, caption);
    return metric;
  }

  function setTournamentAction(button, label, iconName) {
    button.replaceChildren(tournamentIcon(iconName), document.createTextNode(label));
  }

  function tournamentCard(tournament) {
    const card = document.createElement('article');
    card.className = 'tournament-card';

    const cardHeader = document.createElement('div');
    cardHeader.className = 'tournament-card-header';
    const emblem = document.createElement('div');
    emblem.className = 'tournament-emblem';
    emblem.appendChild(tournamentIcon('trophy'));
    const titleGroup = document.createElement('div');
    titleGroup.className = 'tournament-title-group';
    const heading = document.createElement('h2');
    heading.textContent = tournament.name;
    const status = document.createElement('span');
    status.className = 'tournament-status-pill';
    const ready = Boolean(tournament.assignment);
    const open = tournament.status === 'open' && tournament.players_needed > 0;
    status.textContent = ready ? 'Match ready' : tournament.joined ? 'Joined' : open ? 'Open' : 'Full';
    status.dataset.state = ready ? 'ready' : tournament.joined ? 'joined' : open ? 'open' : 'full';
    titleGroup.append(heading, status);
    cardHeader.append(emblem, titleGroup);
    card.appendChild(cardHeader);

    const metrics = document.createElement('div');
    metrics.className = 'tournament-metrics';
    metrics.append(tournamentMetric('players', 'Players', `${tournament.current_players}/${tournament.max_players}`),
      tournamentMetric('level', 'Level', String(tournament.game_level)),
      tournamentMetric('cards', 'Cards', String(tournament.card_count)));
    card.appendChild(metrics);
    if (!ready) {
      const seats = document.createElement('div');
      seats.className = 'tournament-seats';
      const seatLabel = document.createElement('span');
      seatLabel.textContent = tournament.players_needed > 0 ? `${tournament.players_needed} seats left` : 'All seats filled';
      const free = document.createElement('span');
      free.textContent = 'Free entry';
      const progress = document.createElement('progress');
      progress.max = Math.max(1, tournament.max_players);
      progress.value = tournament.current_players;
      progress.setAttribute('aria-label', 'Tournament seats filled');
      seats.append(seatLabel, free, progress);
      card.appendChild(seats);
    }

    const action = document.createElement('button');
    action.type = 'button';
    action.className = 'primary tournament-join';
    action.dataset.tournamentId = String(tournament.id);
    if (tournament.assignment) {
      action.classList.add('tournament-launch');
      action.dataset.matchId = String(tournament.assignment.match_id);
      const assignment = document.createElement('p');
      assignment.className = 'tournament-assignment';
      const assignmentText = document.createElement('span');
      const round = document.createElement('strong');
      round.textContent = tournament.assignment.round_name;
      const opponent = document.createElement('span');
      opponent.textContent = 'vs ' + tournament.assignment.opponent;
      assignmentText.append(round, opponent);
      assignment.append(tournamentIcon('match'), assignmentText);
      card.appendChild(assignment);
      setTournamentAction(action, 'Play in Arena', 'play');
      action.dataset.view = 'arena';
      action.disabled = false;
    } else {
      const label = tournament.joined ? 'Joined — waiting for bracket' : open ? 'Join free tournament' : 'Tournament full';
      setTournamentAction(action, label, tournament.joined ? 'check' : open ? 'join' : 'clock');
      action.disabled = tournament.joined || tournament.status !== 'open' || tournament.players_needed < 1;
    }
    card.appendChild(action);
    if (tournament.assignment) {
      const alternative = document.createElement('button');
      alternative.type = 'button';
      alternative.className = 'tournament-join tournament-launch';
      alternative.dataset.matchId = String(tournament.assignment.match_id);
      alternative.dataset.view = 'bracket';
      setTournamentAction(alternative, 'Play in bracket mode', 'match');
      card.appendChild(alternative);
    }
    return card;
  }

  function renderTournaments(tournaments) {
    const list = byId('tournament-list');
    list.replaceChildren();
    if (!tournaments.length) {
      byId('tournament-status').textContent = 'No eligible free tournaments are open yet. Refresh to check again.';
      return;
    }
    byId('tournament-status').textContent = tournaments.length + ' free tournament'
      + (tournaments.length === 1 ? ' is' : 's are') + ' available.';
    tournaments.forEach(tournament => list.appendChild(tournamentCard(tournament)));
  }

  async function loadTournaments() {
    const button = byId('refresh-tournaments');
    button.disabled = true;
    byId('tournament-status').textContent = 'Loading free tournaments…';
    try {
      const result = await platformRequest('/api/platform/facebook/tournaments');
      renderTournaments(result.tournaments || []);
    } catch (error) {
      byId('tournament-status').textContent = error.message || 'Could not load free tournaments';
    } finally {
      button.disabled = false;
      button.textContent = 'Refresh tournaments';
    }
  }

  async function joinTournament(button) {
    button.disabled = true;
    button.textContent = 'Joining…';
    try {
      await platformRequest(
        '/api/platform/facebook/tournaments/' + button.dataset.tournamentId + '/join',
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}
      );
      await loadTournaments();
    } catch (error) {
      button.disabled = false;
      setTournamentAction(button, 'Join free tournament', 'join');
      byId('tournament-status').textContent = error.message || 'Could not join this tournament';
    }
  }

  async function launchMatch(button) {
    if (changingView) return;
    changingView = true;
    button.disabled = true;
    button.textContent = 'Preparing match…';
    try {
      const result = await platformRequest(
        '/api/platform/facebook/matches/' + button.dataset.matchId + '/launch',
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}
      );
      activeMatch = {id: button.dataset.matchId, room: result.room_code,
        arena: result.arena_path, bracket: result.play_path};
      openMatchView(button.dataset.view || 'arena', result.socket_ticket);
    } catch (error) {
      button.disabled = false;
      setTournamentAction(button, button.dataset.view === 'bracket' ? 'Play in bracket mode' : 'Play in Arena',
        button.dataset.view === 'bracket' ? 'match' : 'play');
      byId('tournament-status').textContent = error.message || 'Could not launch this match';
    } finally { changingView = false; }
  }

  function openMatchView(view, ticket) {
    const path = activeMatch[view];
    if (!path) throw new Error('Match view is unavailable');
    activeMatch.view = view;
    byId('game-status').textContent = view === 'arena' ? 'Live Arena' : 'Bracket mode';
    byId('switch-game-view').textContent = view === 'arena' ? 'Bracket mode' : 'Arena mode';
    byId('game-frame').src = API_ORIGIN + path + '#socket_ticket=' + encodeURIComponent(ticket);
    show('game');
  }

  async function freshTicket(match) {
    return platformRequest('/api/platform/facebook/matches/' + match.id + '/ticket',
      {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
  }

  async function renewMatchTicket() {
    if (!activeMatch || renewingTicket || changingView) return;
    const match = activeMatch;
    renewingTicket = true;
    try {
      const result = await freshTicket(match);
      if (activeMatch !== match || result.room_code !== match.room) return;
      byId('game-frame').contentWindow.postMessage({type:'umshova:match-ticket',
        room_code:match.room, ticket:result.socket_ticket}, API_ORIGIN);
    } catch (error) { byId('game-status').textContent = error.message; }
    finally { renewingTicket = false; }
  }
  window.addEventListener('message', event => {
    if (event.origin === API_ORIGIN && event.source === byId('game-frame').contentWindow &&
        event.data?.type === 'umshova:request-ticket' && event.data.room_code === activeMatch?.room) renewMatchTicket();
  });
  window.setInterval(renewMatchTicket, 60000);
  byId('switch-game-view').addEventListener('click', async () => {
    if (!activeMatch || changingView) return;
    const match = activeMatch;
    changingView = true;
    byId('switch-game-view').disabled = true;
    try {
      const result = await freshTicket(match);
      if (activeMatch === match && result.room_code === match.room)
        openMatchView(match.view === 'arena' ? 'bracket' : 'arena', result.socket_ticket);
    } catch (error) { byId('game-status').textContent = error.message; }
    finally { changingView = false; byId('switch-game-view').disabled = false; }
  });

  async function signedRequest() {
    const challengeResponse = await fetch(API_ORIGIN + '/api/platform/facebook/challenge', {
      credentials: 'include', cache: 'no-store',
    });
    const challenge = await challengeResponse.json();
    if (!challengeResponse.ok) throw new Error(challenge.error || 'Authentication is unavailable');
    const info = await FBInstant.player.getSignedPlayerInfoAsync(JSON.stringify({nonce: challenge.nonce}));
    return {signature: info.getSignature(), challengeToken: challenge.challenge_token};
  }

  async function authenticate(registration) {
    const identity = await signedRequest();
    const payload = {signed_request: identity.signature, challenge_token: identity.challengeToken};
    if (registration) {
      payload.username = byId('username').value.trim();
      payload.accepted_terms = byId('accepted-terms').checked;
    }
    const response = await fetch(API_ORIGIN + '/api/platform/facebook/authenticate', {
      method: 'POST', credentials: 'include',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (response.status === 409 && result.code === 'registration_required') {
      show('registration');
      return;
    }
    if (!response.ok) throw new Error(result.error || 'Facebook sign-in failed');
    enterLobby(result);
  }

  function enterLobby(result) {
    platformSessionToken = result.session_token;
    byId('player-name').textContent = result.user.username;
    const freeTournaments = result.capabilities.free_public_tournaments;
    byId('crossplay-status').textContent = freeTournaments
      ? 'Eligible free public tournaments are available across supported uMshova platforms.'
      : 'Shared public tournaments are waiting for final Meta cross-play approval.';
    byId('tournament-actions').hidden = !freeTournaments;
    show('lobby');
    if (freeTournaments) loadTournaments();
  }

  async function start() {
    if (stagingTest) { show('staging-test'); return; }
    show('loading');
    byId('retry').hidden = true;
    try {
      if (!window.FBInstant) throw new Error('Open this game from Facebook or Messenger');
      setProgress(20);
      await FBInstant.initializeAsync();
      setStatus('Connecting securely to uMshova…');
      setProgress(55);
      await authenticate(false);
      setProgress(90);
      await FBInstant.startGameAsync();
      setProgress(100);
    } catch (error) {
      show('error');
      byId('error-message').textContent = error.message || 'The game could not connect. Check your network and try again.';
    }
  }

  byId('staging-test-form').addEventListener('submit', async event => {
    event.preventDefault();
    if (!stagingTest) return;
    const form = event.currentTarget;
    const button = form.querySelector('button');
    button.disabled = true;
    byId('staging-test-error').textContent = '';
    try {
      const response = await fetch('/api/platform/facebook/staging-test-authenticate', {
        method: 'POST', cache: 'no-store', credentials: 'omit',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({access_code: byId('staging-test-code').value.trim()}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Test sign-in failed');
      form.reset();
      enterLobby(result);
      byId('crossplay-status').textContent = 'Staging multiplayer test using simulated platform identities.';
    } catch (error) {
      byId('staging-test-error').textContent = error.message;
    } finally { button.disabled = false; }
  });

  byId('registration-form').addEventListener('submit', async event => {
    event.preventDefault();
    byId('registration-error').textContent = '';
    try { await authenticate(true); }
    catch (error) { byId('registration-error').textContent = error.message || 'Account creation failed'; }
  });
  byId('retry').addEventListener('click', start);
  byId('error-retry').addEventListener('click', start);
  byId('refresh-tournaments').addEventListener('click', loadTournaments);
  byId('tournament-list').addEventListener('click', event => {
    const button = event.target.closest('.tournament-join');
    if (button && button.classList.contains('tournament-launch')) launchMatch(button);
    else if (button) joinTournament(button);
  });
  byId('back-to-lobby').addEventListener('click', () => {
    activeMatch = null;
    byId('game-frame').src = 'about:blank';
    show('lobby');
    loadTournaments();
  });
  byId('show-linking').addEventListener('click', () => show('linking'));
  byId('back-to-registration').addEventListener('click', () => show('registration'));
  byId('open-account-linking').addEventListener('click', async () => {
    const url = API_ORIGIN + '/login?next=/account%23privacy-controls';
    try { await FBInstant.openExternalLinkAsync(url); }
    catch (_) { byId('error-message').textContent = 'Open ' + url + ' in your browser.'; show('error'); }
  });
  document.querySelectorAll('[data-policy-path]').forEach(button => button.addEventListener('click', async () => {
    const url = API_ORIGIN + button.dataset.policyPath;
    try {
      if (FBInstant.getSupportedAPIs().includes('openExternalLinkAsync')) await FBInstant.openExternalLinkAsync(url);
      else throw new Error('unsupported');
    } catch (_) {
      byId('status').textContent = 'Open ' + url + ' in your browser to read this policy.';
    }
  }));
  window.addEventListener('online', () => { if (!byId('error-panel').hidden) start(); });
  window.addEventListener('offline', () => setStatus('You are offline. Reconnect to continue.'));
  window.setInterval(() => {
    if (platformSessionToken && !byId('lobby-panel').hidden && navigator.onLine) loadTournaments();
  }, 10000);
  const preview = new URLSearchParams(window.location.search).get('preview');
  if ((window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost') && panels.includes(preview)) {
    if (preview === 'lobby') {
      const cardState = new URLSearchParams(window.location.search).get('card_state');
      const assigned = !['open', 'joined', 'full'].includes(cardState);
      const filled = assigned || cardState === 'full';
      byId('player-name').textContent = 'TestPlayer';
      byId('crossplay-status').textContent = 'Eligible free public tournaments are available across supported uMshova platforms.';
      byId('tournament-actions').hidden = false;
      renderTournaments([{
        id: 1, name: 'Friday Free Table', type: 'standard', status: assigned ? 'in_progress' : filled ? 'locked' : 'open',
        card_count: 6, game_level: 1, current_players: filled ? 4 : 2, max_players: 4,
        players_needed: filled ? 0 : 2, joined: assigned || cardState === 'joined',
        assignment: assigned ? {match_id:1, round_name:'Semifinal', opponent:'TestOpponent'} : null,
      }]);
    }
    show(preview);
  } else {
    start();
  }
}());
