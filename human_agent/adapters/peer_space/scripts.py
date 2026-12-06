"""Atomic mutations for lease ownership and stream state changes."""

_CLOCK = """
local function now_ms()
    local stamp = redis.call('TIME')
    return tonumber(stamp[1]) * 1000 + math.floor(tonumber(stamp[2]) / 1000)
end
"""

_EVENT_FIELDS = """
local function field(event, name)
    for i = 1, #event, 2 do
        if event[i] == name then
            return event[i + 1]
        end
    end
end
"""

RENEW_PRESENCE = _CLOCK + """
local lease, profile, directory = KEYS[1], KEYS[2], KEYS[3]
local token, peer_id, profile_data = ARGV[1], ARGV[2], ARGV[3]
local owner = redis.call('GET', lease)
if owner and owner ~= token then
    return 0
end
local now = now_ms()
redis.call('SET', lease, token, 'PX', ARGV[4])
redis.call('SET', profile, profile_data, 'PX', ARGV[5])
redis.call('ZADD', directory, now, peer_id)
redis.call('ZREMRANGEBYSCORE', directory, '-inf', now - tonumber(ARGV[5]))
redis.call('PEXPIRE', directory, ARGV[5])
return now
"""

RELEASE_PRESENCE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

ENQUEUE = _CLOCK + _EVENT_FIELDS + """
local sender, recipient, inbox, dialog = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
if redis.call('GET', sender) ~= ARGV[1] then
    return {'unavailable', 0}
end
local now = now_ms()
local prior = redis.call('XRANGE', dialog, '-', '+', 'COUNT', 1)
if #prior > 0 then
    local queued = prior[1][2]
    if field(queued, 'fingerprint') ~= ARGV[8] then
        return {'conflict', 0}
    end
    return {'queued', tonumber(field(queued, 'deadline_ms')) - now}
end
if redis.call('EXISTS', recipient) == 0 then
    return {'offline', 0}
end
if redis.call('XLEN', inbox) >= tonumber(ARGV[11]) then
    return {'busy', 0}
end
local deadline = now + tonumber(ARGV[9])
local entry_id = redis.call('XADD', inbox, '*',
    'requester_id', ARGV[2], 'peer_id', ARGV[3], 'request_id', ARGV[4],
    'instruction', ARGV[5], 'capability', ARGV[6], 'source_needed', ARGV[7])
redis.call('PEXPIRE', inbox, ARGV[10])
redis.call('XADD', dialog, '*', 'stage', 'queued', 'entry_id', entry_id,
    'fingerprint', ARGV[8], 'deadline_ms', deadline)
redis.call('PEXPIRE', dialog, ARGV[10])
return {'queued', tonumber(ARGV[9])}
"""

UPDATE_DELIVERY = _CLOCK + _EVENT_FIELDS + """
local lease, inbox, dialog = KEYS[1], KEYS[2], KEYS[3]
local token, group, entry_id, action = ARGV[1], ARGV[2], ARGV[3], ARGV[4]
if redis.call('GET', lease) ~= token then
    return {'unavailable'}
end

local function acknowledge()
    redis.call('XACK', inbox, group, entry_id)
    redis.call('XDEL', inbox, entry_id)
    return {'acknowledged'}
end

if action == 'discard' then
    return acknowledge()
end
local first = redis.call('XRANGE', dialog, '-', '+', 'COUNT', 1)
if #first == 0 or field(first[1][2], 'entry_id') ~= entry_id then
    return acknowledge()
end
local last = redis.call('XREVRANGE', dialog, '+', '-', 'COUNT', 1)
local stage = field(last[1][2], 'stage')
if stage == 'finished' then
    return acknowledge()
end
local deadline = tonumber(field(first[1][2], 'deadline_ms'))
local remaining = deadline - now_ms()
local reply
if remaining <= 0 then
    reply = stage == 'running' and ARGV[7] or ARGV[6]
elseif action == 'finish' and stage == 'running' then
    reply = ARGV[5]
elseif stage == 'running' then
    reply = ARGV[8]
else
    redis.call('XADD', dialog, '*', 'stage', 'running')
    return {'running', deadline, remaining}
end
redis.call('XADD', dialog, '*', 'stage', 'finished', 'reply', reply)
return acknowledge()
"""

PUBLISH_OBSERVATION = _EVENT_FIELDS + """
local lease, stream, index = KEYS[1], KEYS[2], KEYS[3]
if redis.call('GET', lease) ~= ARGV[1] then
    return 0
end
local identity = ARGV[2] .. ':' .. ARGV[3]
if redis.call('HEXISTS', index, identity) == 1 then
    return 1
end
if redis.call('XLEN', stream) >= tonumber(ARGV[5]) then
    local oldest = redis.call('XRANGE', stream, '-', '+', 'COUNT', 1)[1][2]
    redis.call('HDEL', index, field(oldest, 'peer_id') .. ':' .. field(oldest, 'observation_id'))
end
redis.call('XADD', stream, 'MAXLEN', '=', ARGV[5], '*',
    'peer_id', ARGV[2], 'observation_id', ARGV[3], 'capability', ARGV[4])
redis.call('HSET', index, identity, 1)
redis.call('PEXPIRE', stream, ARGV[6])
redis.call('PEXPIRE', index, ARGV[6])
return 1
"""
