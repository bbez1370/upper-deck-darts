"""Upper Deck league report importer with safe source diagnostics."""
from flask import Flask, jsonify, send_from_directory
from bs4 import BeautifulSoup
from datetime import datetime
import csv, requests, re, json, pathlib, time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter, defaultdict
from itertools import combinations

ROOT=pathlib.Path(__file__).parent
SCHEDULE=json.loads((ROOT/'schedule.json').read_text())
STANDINGS='https://leagueleader.net/sharedreport.php?operatorid=497&code=98aaaf95-13ba-40ae-800d-f6b6ffa9bb6e'
GAMES='https://leagueleader.net/sharedreport.php?operatorid=497&code=539607b8-de1c-4332-a95e-33c7a8584f89'
GAME_ORDER=('301 D/D','Cricket','501 D/D','Cricket','701 O/D','Cricket','501 D/D')

def canonical_game_format(label):
    cleaned=re.sub(r'[^a-z0-9]','',str(label).lower())
    if cleaned.startswith('301'):return '301'
    if cleaned.startswith('501'):return '501'
    if cleaned.startswith('701'):return '701'
    if 'cricket' in cleaned:return 'cricket'
    return cleaned

def expected_sequence(formats):
    return len(formats)==7 and all(canonical_game_format(actual)==canonical_game_format(expected)
        for actual,expected in zip(formats,GAME_ORDER))

app=Flask(__name__)
cache={'at':0,'data':None}
HEADERS={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36','Accept':'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'}

def norm(s):
    key = re.sub(r'[^a-z]','',str(s).lower().replace('adolphson','adolfson').replace('bengier bengier','bengier'))
    # Use the same team key for the old LeagueLeader label and the new display name.
    return 'gerkoxavier' if key == 'gerkowhite' else key

def display_team(team):
    return 'Gerko White' if norm(team) == 'gerkoxavier' else team

def display_player(player, team):
    if norm(team) == 'gerkoxavier':
        return {'xavier': 'Xavier White', 'gerko': 'Mike Gerko'}.get(norm(player), player)
    return player

def fetch(url):
    response=requests.get(url,timeout=25,headers=HEADERS)
    response.raise_for_status()
    soup=BeautifulSoup(response.content,'html.parser')
    return response,soup

def rows(soup):
    output=[]
    for tr in soup.find_all('tr'):
        cells=tr.find_all(['td','th'],recursive=False)
        if not cells: cells=tr.find_all(['td','th'])
        row=[cell.get_text(' ',strip=True) for cell in cells]
        if row:output.append(row)
    return output

def _number(value):
    try:return float(str(value).replace(',', ''))
    except (TypeError, ValueError):return None

# Current-season roster identity is independent of match-night substitutions.
# Prefer the official roster row when LeagueLeader reports a player on two teams.
CURRENT_ROSTER = {
    'adolfsonkornbau': ('Keith Adolphson', 'Kirk Kornbau'),
    'bengier': ('Crystal Bengier', 'Jeff Bengier'),
    'cadywilson': ('Jon Cady', 'Mike Willson'),
    'conwaybanker': ('Scott Conway', 'Joe Banker'),
    'cregohuff': ('Austyn Crego', 'Wyatt Huff'),
    'fowlersnyder': ('Matt Fowler', 'Ed Snyder'),
    'hartmannfleming': ('Brian Hartmann', 'Todd Fleming'),
    'hedgesmartinez': ('Jeff Hedges', 'Pedro Martinez'),
    'mandellvanson': ('Raymond Mandell', 'Ted VanSon'),
    'nikkiandjess': ('Nikki', 'Jess Proctor'),
    'paynepayne': ('April Payne', 'Matt Payne'),
    'gerkoxavier': ('Mike Gerko', 'Xavier White'),
    'reddingamorese': ('Rick Redding', 'Donald Amorese'),
    'rossdebattista': ('Kurt Ross', 'Daren Debattista'),
    'tysonscott': ('Bob Tyson', 'Eric Scott'),
    'vansonpellegrino': ('Ty Vanson', 'Norma Pellegrino'),
    'vickysbeer': ('Bob Grillo', 'Sam Pellegrino'),
    'wolfangergates': ('Jeremy Wolfanger', 'Bruce Gates'),
}

def is_current_roster_row(row):
    return norm(row['name']) in {norm(name) for name in CURRENT_ROSTER.get(norm(row.get('team')), ())}

def get_standings(rr, prefer_current_roster=False):
    """Detect report table headers instead of nonexistent section-title rows."""
    teams,players,cricket=[],[],[]
    mode=None
    for row in rr:
        if not row:continue
        header=[v.strip().lower() for v in row]
        if header[:4]==['team','win %','games','wins']:
            mode='teams';continue
        if header[:3]==['player','team','ppd']:
            mode='x01';continue
        if header[:3]==['player','team','mpr']:
            mode='cricket';continue
        if header[:3]==['team','against','date']:
            mode=None;continue
        if len(row)<4 or not row[0].strip() or row[0].startswith(('Division:', 'Summary:')):
            continue
        if mode=='teams':
            pct=_number(row[1]); games=_number(row[2]); wins=_number(row[3])
            if pct is None or games is None or wins is None:continue
            teams.append({'name':display_team(row[0]), 'winPct':pct, 'games':int(games), 'wins':int(wins)})
        elif mode in ('x01','cricket'):
            avg=_number(row[2]); games=_number(row[3])
            if avg is None or games is None or not row[1]:continue
            if mode=='x01': players.append({'name':display_player(row[0], row[1]), 'team':display_team(row[1]), 'ppd':avg, 'games':int(games)})
            else: cricket.append({'name':display_player(row[0], row[1]), 'team':display_team(row[1]), 'mpr':avg, 'games':int(games)})
    # Retain one entry per name, but prefer the verified roster team over
    # a substitute appearance for current-season player averages.
    def unique(data, prefer_roster=False):
        positions={};result=[]
        for v in data:
            key=norm(v['name'])
            if key in positions:
                pos=positions[key]
                if prefer_roster and is_current_roster_row(v) and not is_current_roster_row(result[pos]):
                    result[pos]=v
                continue
            positions[key]=len(result);result.append(v)
        return result
    return unique(teams),unique(players, prefer_current_roster),unique(cricket, prefer_current_roster)

def historical_player_row_audit(rr):
    """Detect distinct rows for one player/metric within the same report.
    Repeated identical rows can be display duplicates; differing rows require
    human review before any career average is computed.
    """
    mode=None
    keys={}
    for row in rr:
        if len(row)<4:continue
        header=[str(v).strip().lower() for v in row]
        if header[:3]==['player','team','ppd']:
            mode='PPD';continue
        if header[:3]==['player','team','mpr']:
            mode='MPR';continue
        if header[:4]==['team','win %','games','wins'] or header[:3]==['team','against','date']:
            mode=None;continue
        if mode is None:continue
        name=str(row[0]).strip()
        team=str(row[1]).strip()
        avg=_number(row[2]);games=_number(row[3])
        if not name or not team or avg is None or games is None or games<=0:continue
        key=(norm(name),mode)
        keys.setdefault(key,[]).append((team,avg,int(games)))
    ambiguous={k for k,values in keys.items() if len(set(values))>1}
    examples=[{'name':key[0],'metric':key[1],
              'distinct_rows':[{'team':team,'average':avg,'games':games}
                               for team,avg,games in sorted(set(values))[:8]]}
              for key,values in keys.items() if key in ambiguous]
    return {'ambiguous_keys':ambiguous,
            'conflicting_rows':len(ambiguous),
            'exact_repeat_keys':sum(len(rows)>1 and len(set(rows))==1 for rows in keys.values()),
            'examples':examples[:30]}

def get_games(rr):
    """Location report rows are: team, week, timestamp, win%, games, wins, losses, type, against, at."""
    current=None;mode=False;out=[]
    allowed={'301','501','701','cricket'}
    for row in rr:
        header=[str(v).strip().lower() for v in row]
        if header[:3]==['team','week','date']:
            mode=True;current=None;continue
        # Individual player summaries begin at the next table.
        if header[:2]==['team:',''] or (row and row[0].strip()=='Team:'):
            mode=False;current=None;continue
        if not mode:continue
        if len(row)>=10 and row[0].strip() and not row[2].strip():
            current=row[0].strip();continue
        if len(row)<10 or not current:continue
        date=row[2].strip();kind=row[7].strip();opponent=row[8].strip()
        if canonical_game_format(kind) not in allowed or not opponent or not date:continue
        try:dt=datetime.strptime(date,'%m/%d/%Y %I:%M %p')
        except ValueError:continue
        wins=_number(row[5]); losses=_number(row[6])
        if wins is None or losses is None or wins+losses!=1:continue
        out.append({'team':current,'opponent':opponent,'datetime':date,'format':kind,'win':int(wins)})
    return out

def build_matches(raw):
    """Schedule determines the week. Use either team side, never duplicate mirrored records."""
    bykey={}
    for g in raw:
        try:dt=datetime.strptime(g['datetime'],'%m/%d/%Y %I:%M %p')
        except ValueError:continue
        key=(dt.date(),norm(g['team']),norm(g['opponent']))
        bykey.setdefault(key,[]).append((dt,g))
    output=[]
    for week in SCHEDULE:
        for m in week['matches']:
            home=m['home'];away=m['away']
            if home.startswith('Rank '):continue
            day=datetime.strptime(week['date'],'%m/%d/%Y').date()
            entries=bykey.get((day,norm(home),norm(away)),[])
            is_home=True
            if len(entries)!=7:
                entries=bykey.get((day,norm(away),norm(home)),[])
                is_home=False
            # Week 7 Gerko White v Adolfson Kornbau is a makeup.
            # The original December 2 date is retained on the printed schedule,
            # but the match may be played later. Match only the unique complete
            # seven-game report for this pair, never an assumed result.
            makeup=False
            if len(entries)!=7 and week['num']==7 and {norm(home),norm(away)}=={'gerkoxavier','adolfsonkornbau'}:
                candidates=defaultdict(list)
                for (played_day,report_team,report_opponent),reported in bykey.items():
                    if played_day<=day or {report_team,report_opponent}!={norm(home),norm(away)}:
                        continue
                    if len(reported)==7:
                        candidates[played_day].append((report_team, sorted(reported, key=lambda item:item[0])))
                # Mirrored home/away rows describe one match, not two. Require
                # agreement if both sides are present, and never guess a date.
                if len(candidates)==1:
                    sides=next(iter(candidates.values()))
                    signatures=[[(dt, canonical_game_format(g['format']),
                                  g['win'] if team==norm(home) else 1-g['win']) for dt,g in rows]
                                for team,rows in sides]
                    if all(sig==signatures[0] for sig in signatures):
                        report_team,entries=sides[0]
                        is_home=(report_team==norm(home))
                        makeup=True
            # LeagueLeader may relabel the retired team to Gerko Xavier
            # retroactively. If so, use that row only to recover the actual
            # historical Week 1-6 match; keep the original team label shown.
            if len(entries)!=7 and week['num']<=6 and 'princeprince' in (norm(home),norm(away)):
                alternate_home='Gerko Xavier' if norm(home)=='princeprince' else home
                alternate_away='Gerko Xavier' if norm(away)=='princeprince' else away
                entries=bykey.get((day,norm(alternate_home),norm(alternate_away)),[])
                is_home=True
                if len(entries)!=7:
                    entries=bykey.get((day,norm(alternate_away),norm(alternate_home)),[])
                    is_home=False
            if len(entries)!=7:continue
            entries.sort(key=lambda item:item[0])
            wins=[(0 if g['win'] else 1) if is_home else (1 if g['win'] else 0) for _,g in entries]
            output.append({'week':week['num'],'teams':[home,away], 'wins':wins,
                           'times':[g['datetime'] for _,g in entries],
                           'formats':[g['format'] for _,g in entries],
                           'makeup':makeup,
                           'sequence_valid':expected_sequence([g['format'] for _,g in entries])})
    return output

def report_diagnostic(url):
    try:
        response,soup=fetch(url)
        rr=rows(soup)
        body=' '.join(soup.stripped_strings)
        return {'status':response.status_code,'contentType':response.headers.get('content-type',''),'bytes':len(response.content),'title':soup.title.get_text(' ',strip=True)[:130] if soup.title else '', 'tableRows':len(rr),'firstRows':rr[:4], 'hasTeamStandings':'Team Standings' in body, 'hasDivision':'Division:' in body,'startsWith':body[:250]}
    except Exception as e:return {'error':str(e)[:300]}

def refresh():
    if cache['data'] and time.time()-cache['at']<300:return cache['data']
    _,soupS=fetch(STANDINGS);_,soupG=fetch(GAMES)
    tr=rows(soupS);gr=rows(soupG)
    teams,players,cricket=get_standings(tr, prefer_current_roster=True);games=get_games(gr)
    # During the replacement, LeagueLeader may expose both the retired team
    # and its successor (19 raw rows for 18 active schedule positions).
    if len(teams) not in (17,18,19) or len(games)<100:raise ValueError(f'Unexpected LeagueLeader report layout: {len(teams)} teams, {len(games)} game records. No data was overwritten. Open /api/debug for diagnosis.')
    # Historical Prince Prince games remain available to match Weeks 1-6.
    # Do not mix former players into Gerko White's new player statistics.
    active_teams=[team for team in teams if norm(team['name'])!='princeprince']
    active_players=[player for player in players if norm(player['team'])!='princeprince']
    active_cricket=[player for player in cricket if norm(player['team'])!='princeprince']
    if len(active_teams)>18:raise ValueError(f'Unexpected current team count: {len(active_teams)}. Inspect LeagueLeader team duplicates before showing rankings.')
    payload={'updated':datetime.now().astimezone().isoformat(timespec='seconds'),'teams':active_teams,'players':active_players,'cricket':active_cricket,'matches':build_matches(games),'records':len(games)}

    cache.update(at=time.time(),data=payload)
    return payload

@app.route('/')
@app.route('/league-info')
def home():
    response=send_from_directory(ROOT,'index.html')
    response.headers['Cache-Control']='no-store, max-age=0, must-revalidate'
    return response

@app.route('/profiles')
@app.route('/profiles.html')
def profiles_page():return send_from_directory(ROOT,'profiles.html')

@app.route('/register')
@app.route('/register.html')
def register():return send_from_directory(ROOT,'register.html')
@app.route('/api/live')
def live():
    try:return jsonify(refresh())
    except Exception as e:return jsonify({'error':str(e),'updated':cache['data']['updated'] if cache['data'] else None,'stale':cache['data']}),503
@app.route('/api/debug')
def debug():return jsonify({'standings':report_diagnostic(STANDINGS),'games':report_diagnostic(GAMES)})

# Additional public LeagueLeader report for player-level analytics.
PLAYER_DETAIL='https://leagueleader.net/sharedreport.php?operatorid=497&code=963b7aa0-4cc4-4738-bb52-20240e9ae6c6'

player_games_cache={'at':0,'payload':None}

def get_individual_games(rr):
    """Read per-player game rows from the Location Stats report.
    IMPORTANT: LeagueLeader prints week 0 on individual results, so these
    rows do not have verified calendar dates or schedule-week assignments.
    """
    section=None
    headers={}
    team=None
    player=None
    results={}
    scanned=0
    for row in rr:
        cells=[str(c).strip() for c in row]
        lower=[v.lower() for v in cells]
        if len(lower)>=6 and lower[2]=='week' and lower[3] in ('ppd','mpr') and 'games' in lower and 'wins' in lower:
            section=lower[3]
            headers={name:i for i,name in enumerate(lower) if name}
            team=None
            player=None
            continue
        if not section:
            continue
        if cells[0]=='Team:':
            team=cells[1] if len(cells)>1 else None
            player=None
            continue
        if len(cells)==2 and not cells[0] and cells[1] and team:
            player=cells[1]
            continue
        if not team or not player:
            continue
        def field(name):
            i=headers.get(name)
            return cells[i] if i is not None and i<len(cells) else ''
        if field('week')=='Summary:':
            continue
        n=_number(field(section))
        games=_number(field('games'))
        wins=_number(field('wins'))
        if n is None or games!=1 or wins not in (0,1):
            continue
        # A single genuine one-game row; never interpret a summary as a game.
        scanned+=1
        display_name=display_player(player, team)
        key=(norm(display_name),norm(team))
        item=results.setdefault(key,{'name':display_name,'team':display_team(team),'games':[]})
        achievements={}
        for label,i in headers.items():
            if label in ('week','ppd','mpr','games','wins','game',''):
                continue
            if i>=len(cells):continue
            v=_number(cells[i])
            if v is not None and v>0 and int(v)==v:
                achievements[label.upper()]=int(v)
        item['games'].append({
          'metric':section.upper(),'rate':round(n,2),'win':bool(wins),
          'game':field('game')[:40],
          'achievements':achievements
        })
    people=list(results.values())
    summarize_player_games(people)
    return {'source':'LeagueLeader Location Stats Report',
       'date_verified':False,'week_verified':False,
       'note':'Individual rows have Week 0 and no date. Game rows are displayed in report order only, not assigned to a league week.',
       'player_count':len(people),'game_count':scanned,'players':people}


def summarize_player_games(people):
    for item in people:
        item['summary']={}
        for typ in ('PPD','MPR'):
            group=[g for g in item['games'] if g['metric']==typ]
            if not group:continue
            values=[g['rate'] for g in group]
            count=len(values)
            avg=sum(values)/count
            spread=(sum((v-avg)**2 for v in values)/count)**0.5
            totals={}
            for g in group:
                for label,v in g['achievements'].items():
                    totals[label]=totals.get(label,0)+v
            item['summary'][typ]={
              'games':count,'average_game':round(avg,2),
              'best':max(values),'worst':min(values),'std_dev':round(spread,2),
              'wins':sum(1 for g in group if g['win']),
              'achievements':totals
            }
    people.sort(key=lambda p:(p['team'].lower(),p['name'].lower()))


def normalize_individual_report(result):
    """Make one auditable, canonical seven-slot match per four 01 + three
    Cricket entries. Preserve original rows and their source-relative order.

    This is a local transformation of LeagueLeader data; it never edits
    their published report or invents an absent score.
    """
    normalized=[]
    order=('PPD','MPR','PPD','MPR','PPD','MPR','PPD')
    for person in result['players']:
        ppd=[g for g in person['games'] if g['metric']=='PPD']
        mpr=[g for g in person['games'] if g['metric']=='MPR']
        for metric,items in (('PPD',ppd),('MPR',mpr)):
            for i,g in enumerate(items):
                g['source_metric_index']=i
                g['source_metric_total']=len(items)
        blocks=min(len(ppd)//4,len(mpr)//3)
        person['normalized_blocks']=[]
        for i in range(blocks):
            # Underlying source is grouped by metric. The league's real
            # game order interleaves the 01 and Cricket reports.
            one=ppd[4*i:4*i+4]
            cr=mpr[3*i:3*i+3]
            merged=[one[0],cr[0],one[1],cr[1],
                    one[2],cr[2],one[3]]
            item={'source_block':i+1,'complete':True,
                  'game_count':len(merged),
                  'rows':[{'game_number':j+1,'metric':g['metric'],
                     'rate':g['rate'],'win':g['win'],
                     'source_metric_index':g['source_metric_index'],
                     'source_name':person['name']}
                     for j,g in enumerate(merged)]}
            person['normalized_blocks'].append(item)
        person['normalization']={
            'source_01_rows':len(ppd),'source_cricket_rows':len(mpr),
            'possible_complete_blocks':blocks,
            'unpaired_01_rows':len(ppd)-4*blocks,
            'unpaired_cricket_rows':len(mpr)-3*blocks,
            'source_order':'oldest_to_newest_per_metric',
            'canonical_game_order':list(GAME_ORDER),
            'complete_seven_game_rows':7*blocks}
        normalized.append({'player':person['name'],'team':person['team'],
            **person['normalization']})
    result['preprocessing']={'status':'normalized',
        'method':'Preserve original player rows; split ordered 01 and Cricket rows into 4+3 blocks and interleave the seven known league formats',
        'players':normalized}
    return result


def assign_normalized_report_weeks(result, matches=None):
    """Use *only* defensible complete-chronology or organizer evidence.

    A player with a complete block for EVERY scheduled elapsed week can be
    assigned in chronological order without requiring separately parsed
    team-game wins. Missed weeks require better matching data.
    Organizer-confirmed Week 3 is an additional anchor, but may only
    assign the final 4+3 source rows when Week 3 is still the latest
    scheduled played week and the 12.82 score is uniquely last in 01.
    """
    # Only a recorded, completed team match establishes a played week.
    # Server UTC date may already be Thursday while Wednesday evening
    # results have not happened; never use calendar elapsed weeks.
    matches=matches or []
    completed={int(m['week']) for m in matches if m.get('sequence_valid')}
    calendar={int(w['num']):w for w in SCHEDULE}
    for person in result['players']:
        team=norm(person['team'])
        played=sorted({int(m['week']) for m in matches
            if m.get('sequence_valid') and
            team in (norm(m['teams'][0]),norm(m['teams'][1]))})
        elapsed=[calendar[week] for week in played if week in calendar]
        known={int(w['num']):w['date'] for w in elapsed}
        ppd=[g for g in person['games'] if g['metric']=='PPD']
        mpr=[g for g in person['games'] if g['metric']=='MPR']
        full=person.get('normalized_blocks',[])
        diag=person.setdefault('assignment_diagnostic',{})
        assigned=0
        if full and len(full)==len(elapsed) and (
            len(ppd)==4*len(elapsed) and len(mpr)==3*len(elapsed)):
            for i,week in enumerate(elapsed):
                merged=[ppd[4*i],mpr[3*i],ppd[4*i+1],mpr[3*i+1],
                        ppd[4*i+2],mpr[3*i+2],ppd[4*i+3]]
                for n,g in enumerate(merged,1):
                    if g.get('inferred_week') not in (None,week['num']):continue
                    if g.get('inferred_week') is None:
                        g['inferred_week']=int(week['num'])
                        g['inferred_date']=week['date']
                        g['inferred_game_number']=n
                        g['week_confidence']='complete_report_preprocessing'
                        assigned+=1
        # Joe's documented final 01 rate on Wednesday October 28.
        # If it is still the last 01 result at the end of Week 3, the
        # preceding three 01 results and last three Cricket results form
        # the same seven-game sequence. Never guess scores absent from
        # the original report.
        if (norm(person['name'])=='joebanker' and elapsed and
            int(elapsed[-1]['num'])==3 and len(ppd)>=4 and len(mpr)>=3):
            found=[i for i,g in enumerate(ppd)
                if abs(float(g['rate'])-12.82)<0.005]
            if found==[len(ppd)-1]:
                merged=[ppd[-4],mpr[-3],ppd[-3],mpr[-2],
                        ppd[-2],mpr[-1],ppd[-1]]
                conflicts=[g for g in merged
                    if g.get('inferred_week') not in (None,3)]
                if not conflicts:
                    for n,g in enumerate(merged,1):
                        if g.get('inferred_week') is None:
                            g['inferred_week']=3
                            g['inferred_date']=known[3]
                            g['inferred_game_number']=n
                            g['week_confidence']='organizer_confirmed_normalized_last_block'
                            assigned+=1
                    diag['week_3_preprocessed_games']=7
                else:diag['week_3_preprocess_conflicts']=len(conflicts)
            else:
                diag['week_3_preprocess_note']='12.82 is not the sole latest 01 result'
        diag['normalized_preassignments']=assigned
    return result


def assign_candidate_weeks(result, matches):
    """Read per-player report rows oldest first, newest last.

    A seven-game team match contains four 01 games (301, 501, 701, 501)
    and three Cricket games. Join the separate 01 and Cricket report lists
    back into complete seven-game blocks when counts and all seven
    format/win results verify that the player played whole match(es).
    Align those complete blocks to the dated schedule in chronological
    order; handle skipped weeks without assuming consecutive attendance.
    Otherwise fall back to per-game order-preserving matching. Do not
    publish a week if more than one compatible schedule week remains.
    """
    schedule_dates={int(w['num']):w['date'] for w in SCHEDULE}
    matched=ambiguous=unmatched=full_medley_assigned=0
    match_weeks=sorted(matches,key=lambda m:int(m['week']))

    def uniquely_align(seq, options, compatible):
        """For each item, return all possible option positions across full
        order-preserving alignments. Avoid enumerating exponentially many
        alignments when win/loss sequences happen to repeat.
        """
        m,n=len(seq),len(options)
        if not m or m>n:return None
        forward=[[False]*(n+1) for _ in range(m+1)]
        forward[0][0]=True
        for j in range(n):
            for i in range(m+1):
                if not forward[i][j]:continue
                forward[i][j+1]=True
                if i<m and compatible(i,j):forward[i+1][j+1]=True
        if not forward[m][n]:return None
        suffix=[[False]*(n+1) for _ in range(m+1)]
        for j in range(n+1):suffix[m][j]=True
        for j in range(n-1,-1,-1):
            for i in range(m-1,-1,-1):
                suffix[i][j]=(suffix[i][j+1] or
                               compatible(i,j) and suffix[i+1][j+1])
        return [[j for j in range(n) if forward[i][j] and
                 compatible(i,j) and suffix[i+1][j+1]] for i in range(m)]

    def format_is_compatible(game, slot):
        """Check exact format only if the individual report specifies it."""
        player_type=canonical_game_format(game.get('game',''))
        expected=canonical_game_format(slot)
        return player_type not in ('301','501','701','cricket') or player_type==expected

    def game_matches(game, slot):
        """The individual report sometimes calls every 01 leg simply 'X01'
        or omits the format entirely. The dated team report supplies the
        authoritative 301/501/701 order. Require a format match only when
        the individual row explicitly identifies a specific game type.
        """
        if game['metric']!=slot['metric'] or game['win']!=slot['win']:
            return False
        return format_is_compatible(game,slot['game'])

    for person in result['players']:
        team=norm(person['team'])
        team_matches=[match for match in match_weeks
                      if match.get('sequence_valid') and
                      team in (norm(match['teams'][0]),norm(match['teams'][1]))]
        full_slots=[]
        for match in team_matches:
            slots=[]
            if len(match['wins'])!=7 or len(match['formats'])!=7:continue
            for k,fmt in enumerate(match['formats']):
                kind='MPR' if canonical_game_format(fmt)=='cricket' else 'PPD'
                slots.append({'metric':kind,'game':str(fmt),
                     'win':norm(match['teams'][match['wins'][k]])==team,
                     'week':int(match['week']),
                     'date':schedule_dates.get(int(match['week'])),
                     'game_number':k+1,
                     'is_deciding_game':k==6 and
                         match['wins'][:6].count(0)==3 and match['wins'][:6].count(1)==3})
            if [s['metric'] for s in slots]==['PPD','MPR','PPD','MPR','PPD','MPR','PPD']:
                full_slots.append(slots)

        p01=[g for g in person['games'] if g['metric']=='PPD']
        cricket=[g for g in person['games'] if g['metric']=='MPR']
        complete_block_alignment=False
        person.setdefault('assignment_diagnostic',{}).update({
          'dated_team_matches':len(full_slots),
          'player_01_games':len(p01),
          'player_cricket_games':len(cricket),
          'team_match_weeks':[x[0]['week'] for x in full_slots],
          'game_format_labels':sorted(set(str(g.get('game','')) for g in person['games']))[:20],
          'method':'awaiting alignment'
        })

        # When ALL three reported team matches have a corresponding
        # complete seven-game player block, source chronology alone
        # establishes both the week and game position. The individual
        # 'game' field is not an authoritative 301/501/701 format label:
        # those formats come from the dated team report's fixed medley.
        # This also avoids requiring the individual-result win flag to
        # equal the *team* win for a doubles game.
        if (full_slots and len(p01)==4*len(full_slots)
                and len(cricket)==3*len(full_slots)):
            possible_conflicts=[]
            for i,slots in enumerate(full_slots):
                merged=[p01[4*i],cricket[3*i],p01[4*i+1],
                        cricket[3*i+1],p01[4*i+2],
                        cricket[3*i+2],p01[4*i+3]]
                for g,slot in zip(merged,slots):
                    if g.get('inferred_week') not in (None,slot['week']):
                        possible_conflicts.append({
                            'source_rate':g['rate'],
                            'preassigned_week':g['inferred_week'],
                            'chronological_week':slot['week']})
            if not possible_conflicts:
                complete_block_alignment=True
                person['assignment_diagnostic']['method']='full_attendance_report_order'
                person['assignment_diagnostic']['chronological_full_matches']=len(full_slots)
                for i,slots in enumerate(full_slots):
                    merged=[p01[4*i],cricket[3*i],p01[4*i+1],
                            cricket[3*i+1],p01[4*i+2],
                            cricket[3*i+2],p01[4*i+3]]
                    for g,slot in zip(merged,slots):
                        if g.get('inferred_week') is None:matched+=1
                        g['inferred_week']=slot['week']
                        g['inferred_date']=slot['date']
                        g['inferred_game_number']=slot['game_number']
                        g['inferred_game_format']=slot['game']
                        g['inferred_decider']=slot['is_deciding_game']
                        g['week_confidence']='full_attendance_source_chronology'
                full_medley_assigned+=7*len(full_slots)
            else:
                person['assignment_diagnostic']['chronology_conflicts']=possible_conflicts
        # Otherwise attempt unique order-preserving alignments when
        # some weekly player results are missing.
        # Most doubles players have a 4 x 01 + 3 x Cricket sequence
        # per played match. Match *both* sections together to constrain weeks.
        if not complete_block_alignment and (p01 and cricket and len(p01)%4==0 and len(cricket)%3==0
                and len(p01)//4==len(cricket)//3
                and len(p01)//4<=len(full_slots)):
            count=len(p01)//4
            blocks=[]
            for i in range(count):
                zeros=p01[i*4:(i+1)*4]
                cr=cricket[i*3:(i+1)*3]
                blocks.append([zeros[0],cr[0],zeros[1],cr[1],
                               zeros[2],cr[2],zeros[3]])
            def block_compatible(i,j):
                return all(game_matches(g,slot) for g,slot in zip(blocks[i],full_slots[j]))
            options=uniquely_align(blocks,full_slots,block_compatible)
            if options is not None:
                complete_block_alignment=True
                person['assignment_diagnostic']['method']='complete_seven_game_match'
                for i,possibilities in enumerate(options):
                    weeks={full_slots[j][0]['week'] for j in possibilities}
                    if len(weeks)!=1:
                        for game in blocks[i]:
                            game['candidate_weeks']=sorted(weeks)
                        ambiguous+=7
                        continue
                    j=possibilities[0]
                    slots=full_slots[j]
                    for game,slot in zip(blocks[i],slots):
                        if game.get('inferred_week') not in (None,slot['week']):
                            person['assignment_diagnostic'].setdefault(
                                'preprocessing_match_conflicts',[]).append(
                                {'already':game['inferred_week'],'team_week':slot['week']})
                            continue
                        game['inferred_week']=slot['week']
                        game['inferred_date']=slot['date']
                        game['inferred_game_number']=slot['game_number']
                        game['inferred_decider']=slot['is_deciding_game']
                        game['week_confidence']='verified_full_medley_sequence'
                        matched+=1
                        full_medley_assigned+=1

        if not complete_block_alignment:
            person['assignment_diagnostic']['method']='partial_ordered_alignment'
            person['assignment_diagnostic']['complete_blocks_possible']=(
              bool(p01) and bool(cricket) and len(p01)%4==0 and
              len(cricket)%3==0 and len(p01)//4==len(cricket)//3 and
              len(p01)//4<=len(full_slots))
            # Incomplete weeks, player absences or missing report rows:
            # align the two metric sequences independently, retaining
            # ambiguous games as unassigned rather than guessing dates.
            slots=[slot for group in full_slots for slot in group]
            for metric,seq in [('PPD',p01),('MPR',cricket)]:
                options=[slot for slot in slots if slot['metric']==metric]
                m,n=len(seq),len(options)
                if not m:continue
                if not n or m>n:
                    unmatched+=m
                    continue
                # League organizer's checked example: Joe Banker's 12.82
                # PPD 01 game was played October 28, 2026 (Week 3).
                # Apply only when that score occurs exactly once and is
                # compatible with a Week 3 team slot. Never guess a game
                # number or anchor any other player's matching score.
                known_last=(norm(person['name'])=='joebanker' and
                    metric=='PPD' and
                    sum(abs(float(g['rate'])-12.82)<0.005 for g in seq)==1)
                anchor_i=next((i for i,g in enumerate(seq)
                    if abs(float(g['rate'])-12.82)<0.005),None) if known_last else None
                possible_anchor=(known_last and anchor_i is not None and
                    any(slot['week']==3 and game_matches(seq[anchor_i],slot)
                        for slot in options))
                def compatible(i,j):
                    return (game_matches(seq[i],options[j]) and
                        not (possible_anchor and i==anchor_i and options[j]['week']!=3))
                align=uniquely_align(seq,options,compatible)
                # If a user-confirmed anchor contradicts otherwise valid
                # source data, don't force it: retry without that anchor.
                if align is None and possible_anchor:
                    possible_anchor=False
                    align=uniquely_align(seq,options,compatible)
                if align is None:
                    unmatched+=m
                    continue
                for k,game in enumerate(seq):
                    poss=[options[j] for j in align[k]]
                    weeks={slot['week'] for slot in poss}
                    if len(weeks)==1:
                        slot=poss[0]
                        if game.get('inferred_week') not in (None,slot['week']):
                            person['assignment_diagnostic'].setdefault(
                                'preprocessing_match_conflicts',[]).append(
                                {'already':game['inferred_week'],'team_week':slot['week']})
                            continue
                        game['inferred_week']=slot['week']
                        game['inferred_date']=slot['date']
                        numbers={x['game_number'] for x in poss}
                        if len(numbers)==1:
                            game['inferred_game_number']=slot['game_number']
                            game['inferred_decider']=all(x['is_deciding_game'] for x in poss)
                        game['week_confidence']='unique_ordered_alignment'
                        if possible_anchor and k==anchor_i:
                            game['week_confidence']='organizer_confirmed_week_3'
                        matched+=1
                    elif weeks:
                        game['candidate_weeks']=sorted(weeks)
                        ambiguous+=1
                    else:
                        unmatched+=1

        # A report contains four 01 games and three Cricket games per
        # played team match. When the number of COMPLETE personal blocks
        # equals the number of validated, dated team matches, every
        # week is accounted for and block chronology uniquely establishes
        # the week even if individual W/L labels differ between reports.
        # Never use this fallback when a player skipped a team match.
        blocks_count=(len(p01)//4 if p01 and len(p01)%4==0 and
            cricket and len(cricket)%3==0 and
            len(p01)//4==len(cricket)//3 else 0)
        if not complete_block_alignment and blocks_count and blocks_count==len(full_slots):
            mapped=0
            for i,slots in enumerate(full_slots):
                personal=[p01[4*i],cricket[3*i],p01[4*i+1],
                          cricket[3*i+1],p01[4*i+2],
                          cricket[3*i+2],p01[4*i+3]]
                # Only use the position when each source game format is
                # compatible with the known league game order.
                if not all(format_is_compatible(g,slot['game'])
                    for g,slot in zip(personal,slots)):
                    continue
                for g,slot in zip(personal,slots):
                    if g.get('inferred_week') not in (None,slot['week']):
                        person['assignment_diagnostic'].setdefault(
                            'chronology_conflicts',[]).append({
                                'existing':g['inferred_week'],
                                'ordered_week':slot['week']})
                        continue
                    if g.get('inferred_week') is None:
                        g['inferred_week']=slot['week']
                        g['inferred_date']=slot['date']
                        g['inferred_game_number']=slot['game_number']
                        g['week_confidence']='complete_attendance_chronology'
                        mapped+=1
            person['assignment_diagnostic']['chronology_assigned']=mapped

        # Organizer-confirmed anchor: Joe Banker's 12.82 01 game was
        # game seven on October 28, 2026 (Week 3). Four sequential
        # 01 rows and three sequential Cricket rows constitute a match,
        # but this is usable only when the anchor falls in the fourth
        # 01 position of a complete block. Never apply this to other
        # players or unconfirmed scores.
        if norm(person['name'])=='joebanker' and not complete_block_alignment:
            confirmed=[(i,g) for i,g in enumerate(p01)
                       if abs(float(g['rate'])-12.82)<0.005]
            if len(confirmed)==1:
                anchor_i,g=confirmed[0]
                if g.get('inferred_week') not in (None,3):
                    person['assignment_diagnostic']['organizer_override_conflict']=g['inferred_week']
                if g.get('inferred_week') is None:
                    g['inferred_week']=3
                    g['inferred_date']='10/28/2026'
                    g['inferred_game_number']=7
                    g['week_confidence']='organizer_confirmed'
                if (anchor_i%4==3 and
                    len(p01)>=4*(anchor_i//4+1) and
                    len(cricket)>=3*(anchor_i//4+1)):
                    b=anchor_i//4
                    personal=[p01[4*b],cricket[3*b],p01[4*b+1],
                              cricket[3*b+1],p01[4*b+2],
                              cricket[3*b+2],p01[4*b+3]]
                    expected=['301','cricket','501','cricket',
                              '701','cricket','501']
                    if all(format_is_compatible(row,fmt)
                        for row,fmt in zip(personal,expected)):
                        added=0
                        conflicts=[]
                        for number,row in enumerate(personal,1):
                            if row.get('inferred_week') not in (None,3):
                                conflicts.append({'game':number,
                                                  'assigned':row['inferred_week']})
                                continue
                            if row.get('inferred_week') is None:added+=1
                            row['inferred_week']=3
                            row['inferred_date']='10/28/2026'
                            row['inferred_game_number']=number
                            row['week_confidence']='organizer_confirmed_block'
                        person['assignment_diagnostic']['week_3_block_companions_assigned']=added
                        if conflicts:
                            person['assignment_diagnostic']['week_3_block_conflicts']=conflicts
                    else:
                        person['assignment_diagnostic']['week_3_block_status']='format conflict'
                else:
                    person['assignment_diagnostic']['week_3_block_status']=(
                        'not a complete four-01 / three-Cricket block')
            else:
                person['assignment_diagnostic']['organizer_override_status']=(
                    '12.82 score not uniquely present; no override applied')
        # Recompute counts from actual assignments after every pass;
        # diagnostics must agree with the rows returned to the frontend.
        person['assignment_diagnostic']['assigned_final']=sum(
            g.get('inferred_week') is not None for g in person['games'])
        person['assignment_diagnostic']['unassigned_final']=sum(
            g.get('inferred_week') is None for g in person['games'])
        byweek={}
        for g in person['games']:
            week=g.get('inferred_week')
            if week is None:continue
            item=byweek.setdefault(str(week),{'week':week,
                'date':schedule_dates.get(week),'PPD':[],'MPR':[]})
            item[g['metric']].append(g['rate'])
        person['assignment_diagnostic'].update(
            assigned=sum(bool(g.get('inferred_week')) for g in person['games']),
            unassigned=sum(not bool(g.get('inferred_week')) for g in person['games']),
            found_full_match_order=bool(full_slots),
            latest_01_result=p01[-1]['rate'] if p01 else None,
            latest_01_week=p01[-1].get('inferred_week') if p01 else None)
        person['weekly']=[{'week':v['week'],'date':v['date'],
            'PPD':{'games':len(v['PPD']),
                   'average':round(sum(v['PPD'])/len(v['PPD']),2)} if v['PPD'] else None,
            'MPR':{'games':len(v['MPR']),
                   'average':round(sum(v['MPR'])/len(v['MPR']),2)} if v['MPR'] else None}
            for v in sorted(byweek.values(),key=lambda x:x['week'])]
    assigned_final=sum(g.get('inferred_week') is not None
        for person in result['players'] for g in person['games'])
    total_games=sum(len(person['games']) for person in result['players'])
    result['matching']={'assigned':assigned_final,'ambiguous':ambiguous,
       'unmatched':total_games-assigned_final,
       'full_medley_assigned':full_medley_assigned,
       'method':'Player game lists oldest-to-newest; match complete 301/Cricket/501/Cricket/701/Cricket/501 medleys to dated team results including win/loss and skipped weeks, then order-preserving partial-game fallback',
       'game_order':list(GAME_ORDER),
       'validated_matches':sum(bool(m.get('sequence_valid')) for m in matches),
       'invalid_sequence_matches':sum(not bool(m.get('sequence_valid')) for m in matches),
       'caveat':'LeagueLeader prints Week 0 on player rows. Weeks are assigned only when ordered games match dated team results unambiguously. Scores alone cannot identify an otherwise ambiguous week.'}
    result['week_verified']=False
    return result


# Historical league archives: only supplied public report URLs are used.
career_cache={'at':0,'payload':None}

def _historical_label(soup,rr):
    title=soup.title.get_text(' ',strip=True) if soup.title else ''
    head=' '.join(str(v) for row in rr[:24] for v in row)[:1500]
    combined=title+' '+head
    seasons=re.findall(r'20(?:2[0-9]|3[0-9])',combined)
    if len(seasons)>=2 and 0<int(seasons[1])-int(seasons[0])<=2:
        return seasons[0]+'–'+seasons[1][-2:]
    if seasons:return seasons[0]+' (season unverified)'
    return title[:95] or 'Unlabeled historical report'

def _fetch_archived_safely(source):
    try:return fetch(source['url'])
    except Exception as error:return error

def historical_careers():
    if career_cache['payload'] and time.time()-career_cache['at']<1800:
        return career_cache['payload']
    sources=json.loads((ROOT/'historical_sources.json').read_text())
    entries=[];records={};seen_season_rows=set()
    # Load the five independent reports concurrently to avoid long serial waits.
    with ThreadPoolExecutor(max_workers=5) as pool:
        fetched=list(pool.map(_fetch_archived_safely,sources))
    for number,source in enumerate(sources,1):
        url=source['url']
        record={'report_number':number,'url':url,'status':'unavailable','season':None}
        try:
            fetched_result=fetched[number-1]
            if isinstance(fetched_result,Exception):raise fetched_result
            _,soup=fetched_result
            rr=rows(soup)
            label=source.get('season') if source.get('verified') and source.get('season') else None
            detected_label=_historical_label(soup,rr)
            teams,p01,pcr=get_standings(rr)
            audit=historical_player_row_audit(rr)
            record.update(season=label,season_confirmed=bool(label),suggested_season=None if label else detected_label,rows=len(rr),players_01=len(p01),players_cricket=len(pcr),
                          conflicting_player_rows=audit['conflicting_rows'],
                          repeated_identical_rows=audit['exact_repeat_keys'],
                          ambiguous_examples=audit['examples'][:12])
            record['ambiguous_player_metrics_excluded']=0
            if not p01 and not pcr:
                record['status']='unrecognized report layout'
            elif not label:
                # Report can be read but its season has not been confirmed.
                # Exclude from career totals to avoid double-counting a season.
                record['status']='awaiting season confirmation'
            else:
                record['status']='parsed'
                # Deduplicate repeated source snapshots of the same player's season.
                # Exact normalized player names only; never fuzzy-merge two people.
                for metric,arr in [('PPD',p01),('MPR',pcr)]:
                    for p in arr:
                        if (norm(p['name']),metric) in audit['ambiguous_keys']:
                            record['ambiguous_player_metrics_excluded']+=1
                            continue
                        games=int(p['games'])
                        if games<=0:continue
                        avg=float(p['ppd'] if metric=='PPD' else p['mpr'])
                        name=p['name'].strip()
                        key=norm(name)
                        if not key:continue
                        unique=(key,label,metric)
                        if unique in seen_season_rows:
                            record['duplicate_rows_omitted']=record.get('duplicate_rows_omitted',0)+1
                            continue
                        seen_season_rows.add(unique)
                        item=records.setdefault(key,{'name':name,'seasons':[]})
                        item['seasons'].append({'season':label,'metric':metric,'average':avg,
                                                 'games':games,'team':p['team'],'report_number':number,'source_player':name})
        except Exception as error:
            record['error']=str(error)[:130]
        entries.append(record)
    current={'status':'unavailable','season':'2026–27'}
    try:
        payload=refresh()
        current['status']='parsed'
        for metric,arr in [('PPD',payload['players']),('MPR',payload['cricket'])]:
            for p in arr:
                name=p['name'].strip();key=norm(name)
                if not key or int(p['games'])<=0:continue
                entry=records.setdefault(key,{'name':name,'seasons':[]})
                unique=(key,'2026–27',metric)
                if unique not in seen_season_rows:
                    seen_season_rows.add(unique)
                    entry['seasons'].append({'season':'2026–27','metric':metric,
                        'average':float(p['ppd'] if metric=='PPD' else p['mpr']),
                        'games':int(p['games']),'team':p['team'],'report_number':0,'source_player':name})
    except Exception as error:
        current['error']=str(error)[:130]
    players=[]
    for p in records.values():
        career={}
        for metric in ('PPD','MPR'):
            data=[row for row in p['seasons'] if row['metric']==metric]
            games=sum(row['games'] for row in data)
            if games:
                career[metric]={'game_weighted_estimate':round(sum(row['average']*row['games'] for row in data)/games,2),
                    'games':games,'seasons':len(set(row['season'] for row in data))}
        p['career']=career
        p['seasons'].sort(key=lambda row:(row['season'],row['metric']))
        players.append(p)
    players.sort(key=lambda p:p['name'].lower())
    output={'record_status':'official','league':'Upper Deck Dart League','approved_seasons':['2021–22','2022–23','2023–24','2024–25','2025–26'],'career_average_method':'game_weighted_from_published_season_averages','updated':datetime.now().astimezone().isoformat(timespec='seconds'),
        'reports':entries,'current':current,'players':players,'player_count':len(players),
        'method':'Season PPD/MPR values weighted by games as an estimate; exact career averages require dart/mark totals.',
        'warnings':['Confirmed historical season labels are supplied by the league organizer.','Different player rows for the same name and metric in one report are excluded until reviewed.','Names with changed spellings require organizer-approved merge decisions.','Game-count-weighted career statistics are estimates, not exact dart- or mark-weighted averages.']}
    career_cache.update(at=time.time(),payload=output)
    return output

@app.route('/api/careers')
def careers():
    try:return jsonify(historical_careers())
    except Exception as error:return jsonify({'error':str(error)[:200]}),503


# Official cumulative scoring achievements from the organizer-provided LeagueLeader report.
# These values are NOT estimated by summing inferred individual week assignments.
ACHIEVEMENTS_REPORT='https://leagueleader.net/sharedreport.php?operatorid=497&code=b4ac42c8-fc0b-48ad-9a93-8830123b52b4'
achievement_cache={'at':0,'payload':None}
SCORING_KEYS={
 'low_tons':{'LT','LTON','LTONS','LOWTON','LOWTONS','LOWTON100'},
 'high_tons':{'HT','HTON','HTONS','HIGHTON','HIGHTONS'},
 'ton_80s':{'180','180S','TON80','TON80S','T80','T80S'},
 'hat_tricks':{'HAT','HATS','HATTRICK','HATTRICKS'},
 'white_horses':{'WH','WHORSE','WHORSES','WHRSE','WHITEHORSE','WHITEHORSES'},
 'marks_5':{'5M','5MR','5MARK','5MARKS'},
 'marks_6':{'6M','6MR','6MARK','6MARKS'},
 'marks_7':{'7M','7MR','7MARK','7MARKS'},
 'marks_8':{'8M','8MR','8MARK','8MARKS'},
 'marks_9':{'9M','9MR','9MARK','9MARKS'},
}
def scoring_header(s):
    return re.sub(r'[^A-Z0-9]','',str(s).upper())

def parse_scoring_report(soup):
    """Parse both conventional player tables and LeagueLeader grouped player reports.

    Grouped Location Stats reports identify players on separate rows and put
    achievements in Summary: rows, not in a Player column. Prefer summary
    counts over individual one-game rows to prevent duplicate totals.
    """
    parsed=[]
    headers_found=[]
    sample_rows=[]
    aliases={key:set(values) for key,values in SCORING_KEYS.items()}
    person_keys={'PLAYER','PLAYERNAME','NAME'}
    team_keys={'TEAM','TEAMNAME'}
    for table_number,table in enumerate(soup.find_all('table')):
        heading=table.find_previous(['h2','h3','h4','h5'])
        title=heading.get_text(' ',strip=True) if heading else ''
        header=None
        team=''
        person=''
        metric='OTHER'
        for tr in table.find_all('tr'):
            cells=tr.find_all(['td','th'],recursive=False) or tr.find_all(['td','th'])
            row=[cell.get_text(' ',strip=True) for cell in cells]
            if not row:continue
            if len(sample_rows)<8:sample_rows.append(row[:18])
            normalized=[scoring_header(x) for x in row]
            if len(row)>1 and normalized[0]=='TEAM' and normalized[1] not in ('AGAINST','WINS','GAMES','NAME'):
                team=row[1].strip()
                person=''
                continue
            achievement_columns={k:[i for i,label in enumerate(normalized) if label in names]
                                 for k,names in aliases.items()}
            if any(achievement_columns.values()) and (set(normalized)&(person_keys|{'WEEK','GAMES','PPD','MPR','LOWTONS'})):
                header=normalized
                metric=('MPR' if 'MPR' in header and 'PPD' not in header else
                        'PPD' if 'PPD' in header and 'MPR' not in header else 'OTHER')
                headers_found.append({'table':table_number,'columns':row[:45],'section':title})
                continue
            if header is None:continue
            # A team's roster follows its Team: heading; LeagueLeader stores
            # the player name in a standalone second cell.
            if len(row)==2 and not row[0].strip() and row[1].strip():
                person=row[1].strip()
                continue
            player_col=next((i for i,k in enumerate(header) if k in person_keys),None)
            if player_col is not None:
                if player_col>=len(row):continue
                candidate=row[player_col].strip()
                if not candidate or scoring_header(candidate) in {'PLAYER','TOTAL','TOTALS','SUMMARY','TEAM'}:continue
                person=candidate
            elif not person:
                continue
            first=scoring_header(row[0])
            summary=any(scoring_header(cell)=='SUMMARY' for cell in row[:3])
            if first in {'TOTAL','TOTALS','DIVISIONTOTALS','TEAMTOTALS'}:continue
            team_col=next((i for i,k in enumerate(header) if k in team_keys),None)
            effective_team=(row[team_col].strip() if team_col is not None and team_col<len(row)
                            and row[team_col].strip() else team)
            if effective_team.lower() in ('team:','team'):effective_team=team
            values={}
            for category,names in aliases.items():
                indices=[i for i,col in enumerate(header) if col in names]
                amounts=[_number(row[i]) for i in indices if i<len(row)]
                integers=[int(n) for n in amounts if n is not None and n>=0 and int(n)==n]
                if integers:values[category]=sum(integers)
            if not values:continue
            games_idx=next((i for i,key in enumerate(header) if key=='GAMES'),None)
            games=_number(row[games_idx]) if games_idx is not None and games_idx<len(row) else None
            if player_col is None and not summary and games!=1:
                # Grouped report non-summary subtotal rows are ambiguous.
                continue
            parsed.append({'name':display_player(person, effective_team),'team':display_team(effective_team),'metric':metric,
                           'stats':values,'is_summary':summary,
                           'all_formats':any(word in title.lower() for word in
                                             ('all games','all formats','combined','overall')),
                           'table':table_number})
    grouped={}
    for entry in parsed:
        key=(norm(entry['name']),norm(entry['team']))
        group=grouped.setdefault(key,{'name':entry['name'],'team':entry['team'],'entries':[]})
        group['entries'].append(entry)
    players=[]
    reported=set()
    for group in grouped.values():
        totals={}
        for category in SCORING_KEYS:
            matching=[e for e in group['entries'] if category in e['stats']]
            if not matching:
                totals[category]=None
                continue
            reported.add(category)
            # A cumulative row covers the same underlying games as the
            # detailed game lines in that metric and table.
            summaries=[e for e in matching if e['is_summary']]
            if summaries:matching=summaries
            all_formats=[e for e in matching if e['all_formats']]
            if all_formats:matching=all_formats
            by_section={}
            for e in matching:
                key=(e['metric'],e['table'])
                if e['is_summary']:
                    by_section[key]=max(by_section.get(key,0),e['stats'][category])
                else:
                    by_section[key]=by_section.get(key,0)+e['stats'][category]
            totals[category]=sum(by_section.values())
        players.append({'name':group['name'],'team':group['team'],
                        'achievements':totals})
    players.sort(key=lambda p:(p['name'].lower(),p['team'].lower()))
    return {'source':'LeagueLeader scoring achievements report',
            'report_url':ACHIEVEMENTS_REPORT,'players':players,
            'player_count':len(players),'table_count':len(headers_found),
            'reported_categories':sorted(reported),
            'raw_player_rows':len(parsed),'detected_headers':headers_found[:10],
            'sample_rows':sample_rows[:8]}

@app.route('/api/scoring-records')
def scoring_records():
    now=time.time()
    if achievement_cache['payload'] and now-achievement_cache['at']<300:
        return jsonify(achievement_cache['payload'])
    try:
        _,soup=fetch(ACHIEVEMENTS_REPORT)
        result=parse_scoring_report(soup)
        if result['table_count']==0 or result['raw_player_rows']==0:
            return jsonify({'error':'Scoring report has no recognizable player achievement tables',
                            'tables':result['table_count'],'rows':result['raw_player_rows'],
                            'detected_headers':result.get('detected_headers',[]),
                            'sample_rows':result.get('sample_rows',[])}),503
        achievement_cache.update({'at':now,'payload':result})
        return jsonify(result)
    except Exception as error:
        if achievement_cache['payload']:
            return jsonify({**achievement_cache['payload'],'stale':True})
        return jsonify({'error':'Could not load official scoring report: '+str(error)}),503

def player_game_signature(game):
    return (game['metric'], canonical_game_format(game['game']), game['win'])


def candidate_player_games(live, historical, matches, team_key):
    """Reconcile a player's slot-ordered report against audited games and dated team results."""
    full_game_count = len(live) - len(historical)
    remaining_matches, remainder = divmod(full_game_count, len(GAME_ORDER))
    if remainder or not 0 <= remaining_matches <= len(matches):
        return None

    slots = [(n, 'MPR' if label == 'Cricket' else 'PPD', canonical_game_format(label))
             for n, label in enumerate(GAME_ORDER, 1)]
    live_by_metric = {metric: [game for game in live if game['metric'] == metric]
                      for metric in ('PPD', 'MPR')}
    # Slot ordering is chronological within each distinct game position.
    # Use timestamps, not calendar dates, so a makeup and regular match on
    # the same night can still be independently reconciled.
    history = {(game['inferred_game_number'], datetime.fromisoformat(game['played_at'])): game
               for game in historical}
    if len(history) != len(historical):
        return None
    candidate_times = [[datetime.strptime(t, '%m/%d/%Y %I:%M %p') for t in match['times']]
                       for match in matches]
    candidates = []
    for chosen in combinations(range(len(matches)), remaining_matches):
        pending = {(n, candidate_times[i][n-1]): matches[i]
                   for i in chosen for n in range(1, 8)}
        if len(pending) != len(chosen) * 7 or history.keys() & pending.keys():
            continue
        expected = {metric: [] for metric in live_by_metric}
        for n, metric, game_format in slots:
            for stamp in sorted({stamp for slot, stamp in history.keys() | pending.keys() if slot == n}):
                expected[metric].append((n, stamp, game_format))
        assignments = []
        for metric, current in live_by_metric.items():
            if len(expected[metric]) != len(current):
                break
            for (n, date, game_format), game in zip(expected[metric], current):
                old = history.get((n, date))
                if old is not None:
                    if (player_game_signature(old) != player_game_signature(game)
                            or abs(old['rate'] - game['rate']) > 0.0100001):
                        break
                    continue
                match = pending[n, date]
                side = [norm(team) for team in match['teams']].index(team_key)
                if (canonical_game_format(game['game']) != game_format
                        or (game['win'] and match['wins'][n - 1] != side)):
                    break
                assignments.append({**game, 'inferred_week': match['week'],
                    'inferred_date': match['times'][n - 1].split(' ', 1)[0],
                    'inferred_game_number': n, 'inferred_game_format': match['formats'][n - 1],
                    'inferred_decider': n == 7 and sum(match['wins'][:6]) == 3,
                    'week_confidence': 'reconciled_live_report'})
            else:
                continue
            break
        else:
            candidates.append(assignments)
    return candidates


def match_player_games(live, historical, matches, team_key):
    candidates = candidate_player_games(live, historical, matches, team_key)
    return candidates[0] if candidates and len(candidates) == 1 else None


def resolve_team_games(options, upcoming, team):
    """Resolve attendance jointly: two distinct players and exactly one winning
    player on the winning side in every slot. Keep only matches identical in
    every feasible assignment, not an arbitrary solution for substitutes."""
    if any(not candidates for _, candidates in options):
        return {}
    options = sorted(options, key=lambda item: len(item[1]))
    expected = {(m['week'], n): int(m['wins'][n-1] ==
                [norm(t) for t in m['teams']].index(team))
                for m in upcoming for n in range(1, 8)}
    slots = defaultdict(list)
    consensus = None
    nodes = 0
    limit = 100000

    def search(i):
        nonlocal consensus, nodes
        nodes += 1
        if nodes > limit:
            return
        if i == len(options):
            if any(len(slots[k]) != 2 or sum(g['win'] for _, g in slots[k]) != wins
                   for k, wins in expected.items()):
                return
            solution = {m['week']: [(key, g) for n in range(1, 8)
                        for key, g in sorted(slots[m['week'], n], key=lambda item: item[0])]
                        for m in upcoming}
            consensus = solution if consensus is None else {
                week: games for week, games in consensus.items() if solution[week] == games}
            return
        key, candidates = options[i]
        for assignments in candidates:
            touched = []
            for g in assignments:
                slot = (g['inferred_week'], g['inferred_game_number'])
                current = slots[slot]
                if (len(current) >= 2 or sum(x['win'] for _, x in current) + g['win'] > expected[slot]
                        or sum(not x['win'] for _, x in current) + (not g['win']) > 2-expected[slot]):
                    break
                current.append((key, g))
                touched.append(slot)
            else:
                search(i+1)
            for slot in touched:
                slots[slot].pop()
            if nodes > limit:
                return

    search(0)
    # A truncated search cannot establish uniqueness.
    return (consensus or {}) if nodes <= limit else {}


def reconcile_live_player_games(people, live_players, matches, first_week):
    """Publish only matchups whose two sides independently reconcile to all 14 slots."""
    team_matches = defaultdict(list)
    for match in matches:
        if not match['sequence_valid'] or match['week'] < first_week:
            continue
        for team in map(norm, match['teams']):
            team_matches[team].append(match)

    live_by_key = {}
    for person in live_players:
        player, team = norm(person['name']), norm(person['team'])
        # LeagueLeader retroactively relabels the retired pair to the successor
        # team. Match their dated historical identity, never the new roster.
        if team == 'gerkoxavier' and player in ('scottprince', 'caroleeprince') and (player, 'princeprince') in people:
            team = 'princeprince'
        live_by_key[player, team] = person
    keys = people.keys() | live_by_key.keys()
    proposed = defaultdict(list)
    for team, upcoming in team_matches.items():
        options = []
        for key in sorted(key for key in keys if key[1] == team):
            historical = people.get(key, {}).get('games', [])
            live = live_by_key.get(key, {}).get('games', [])
            options.append((key, candidate_player_games(live, historical, upcoming, team)))
        if len({m['week'] for m in upcoming}) != len(upcoming):
            continue
        resolved = resolve_team_games(options, upcoming, team)
        for match in upcoming:
            if match['week'] in resolved:
                key = (match['week'], *sorted(map(norm, match['teams'])))
                proposed[key].extend(resolved[match['week']])

    completed = Counter()
    for key, games in proposed.items():
        if len(games) != 28:
            continue
        completed[key[0]] += 1
        for person_key, game in games:
            live_person = live_by_key[person_key]
            person = people.setdefault(person_key, {'name': live_person['name'],
                'team': live_person['team'], 'games': []})
            person['games'].append(game)
    return completed


def verified_player_games(live_players, matches=()):
    """Preserve timestamped results and add only reconciled matches from the live report."""
    people={}
    weeks={}
    with (ROOT/'verified_player_games.csv').open(newline='',encoding='utf-8') as report:
        for row in csv.DictReader(report):
            key=(norm(row['player']),norm(row['team']))
            person=people.setdefault(key,{'name':row['player'],'team':row['team'],'games':[]})
            week=int(row['week'])
            stamp=datetime.fromisoformat(row['played_at'])
            date=stamp.strftime('%m/%d/%Y')
            weeks[week]=date
            person['games'].append({
                'metric':'MPR' if canonical_game_format(row['format'])=='cricket' else 'PPD',
                'rate':float(row['rate']),'win':row['win']=='1',
                'game':row['format'],'achievements':json.loads(row['achievements']),
                'scoring_total':int(row['scoring_total']),'darts':int(row['darts']),
                'played_at':row['played_at'],'inferred_week':week,'inferred_date':date,
                'inferred_game_number':int(row['game_number']),
                'inferred_game_format':row['format'],'inferred_decider':row['decider']=='1',
                'week_confidence':'timestamped_export',
            })

    export_week = max(weeks)
    reconciled = reconcile_live_player_games(people, live_players, matches, export_week + 1)
    complete_weeks = set(weeks)
    for week in SCHEDULE:
        if reconciled[week['num']] == len(week['matches']) and week['matches']:
            complete_weeks.add(week['num'])
    pending_weeks = sorted({match['week'] for match in matches if match['week'] not in complete_weeks})

    players=list(people.values())
    summarize_player_games(players)
    verified=0
    total=0
    for person in players:
        by_week={}
        for game in person['games']:
            week=game.get('inferred_week')
            if week is not None:
                by_week.setdefault(week,{'PPD':[],'MPR':[]})[game['metric']].append(game['rate'])
                weeks[week] = game['inferred_date']
        person['weekly']=[{
            'week':week,'date':weeks[week],
            **{metric:{'games':len(rates),'average':round(sum(rates)/len(rates),2)} if rates else None
               for metric,rates in metrics.items()},
        } for week,metrics in sorted(by_week.items())]
        count=sum(len(v['PPD'])+len(v['MPR']) for v in by_week.values())
        person['assignment_diagnostic']={
            'assigned_final':count,'unassigned_final':len(person['games'])-count,
            'team_match_weeks':sorted(by_week),
            'player_01_games':sum(g['metric']=='PPD' for g in person['games']),
            'player_cricket_games':sum(g['metric']=='MPR' for g in person['games']),
        }
        verified+=count
        total+=len(person['games'])
    return {'players':players,'game_count':total,'player_count':len(players),
            'source':'LeagueLeader timestamped export and Location Stats Report',
            'verified_through_week':max(complete_weeks),'verified_through_date':weeks[max(complete_weeks)],
            'timestamped_through_week':export_week,'verified_weeks':sorted(complete_weeks),
            'pending_weeks':pending_weeks,
            'matching':{'assigned':verified,'unmatched':total-verified}}


@app.route('/api/player-games')
def individual_game_stats():
    """Serve audited player slots and reconcile new matches from LeagueLeader."""
    if player_games_cache['payload'] and time.time()-player_games_cache['at']<300:
        return jsonify(player_games_cache['payload'])
    live_note=None
    matches=[]
    try:
        _,soup=fetch(PLAYER_DETAIL)
        report_rows=rows(soup)
        live=get_individual_games(report_rows)
        if live['game_count']<20 or live['player_count']<5:
            raise ValueError('Unrecognized player game table layout')
        live_players=live['players']
        matches=build_matches(get_games(report_rows))
    except Exception:
        live_note='Live player report unavailable. Showing the last verified results.'
        live_players=[]
    result=verified_player_games(live_players, matches)
    previous=player_games_cache['payload']
    if previous and (result['game_count'] < previous['game_count'] or
                     not set(previous['verified_weeks']).issubset(result['verified_weeks'])):
        pending=sorted(set(result['pending_weeks'])-set(previous['verified_weeks']))
        result={**previous, 'pending_weeks':pending}
        live_note=live_note or 'The latest report changed. Showing the last verified player weeks.'
    if live_note:
        result['live_note']=live_note
    result['updated']=datetime.now().astimezone().isoformat(timespec='seconds')
    player_games_cache.update(at=time.time(),payload=result)
    return jsonify(result)

@app.route('/api/player-report-inspect')
def player_report_inspect():
    """Return bounded table samples to verify the public report schema before using player-level statistics."""
    try:
        response,soup=fetch(PLAYER_DETAIL)
        rr=rows(soup)
        samples=[]
        keywords=('player','date','ppd','mpr','highest','out','wins','week','cricket','301','501')
        for idx,row in enumerate(rr):
            joined=' '.join(str(x) for x in row).lower()
            if any(word in joined for word in keywords) and len(samples)<24:
                samples.append({'row':idx,'columns':row[:20],'following':rr[idx+1:idx+3]})
        return jsonify({'available':True,'status':response.status_code,'bytes':len(response.content),
                        'title':soup.title.get_text(' ',strip=True)[:200] if soup.title else '',
                        'row_count':len(rr),'first_rows':rr[:12],'section_samples':samples})
    except Exception as error:
        return jsonify({'available':False,'error':str(error)[:250]}),502

if __name__=='__main__':app.run(host='0.0.0.0',port=8000,debug=False)

