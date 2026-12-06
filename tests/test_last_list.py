from kodimate import channels, db, last_list


def _conn(tmp_path):
    return db.open_db(str(tmp_path / 'k.db'))


def _provider(conn, pid, enabled=1, sort_order=0):
    conn.execute("INSERT INTO provider (id, kind, name, enabled, sort_order, m3u_url) "
                 "VALUES (?, 'm3u', ?, ?, ?, 'http://x')", (pid, 'P%d' % pid, enabled, sort_order))


def _group(conn, gid, pid, name, sort_order=0):
    conn.execute("INSERT INTO channel_group (id, provider_id, name, sort_order) VALUES (?, ?, ?, ?)",
                 (gid, pid, name, sort_order))


def _channel(conn, cid, pid, gid, key):
    conn.execute("INSERT INTO channel (id, provider_id, channel_key, name, normalised_name, stream_url, "
                 "position, group_id) VALUES (?, ?, ?, ?, ?, 'http://s', ?, ?)",
                 (cid, pid, key, key, key, cid, gid))


def _two_groups(conn):
    _provider(conn, 1)
    _group(conn, 10, 1, 'News', 0)
    _group(conn, 11, 1, 'Sport', 1)
    _channel(conn, 100, 1, 10, 'a')
    _channel(conn, 101, 1, 11, 'b')


def test_default_is_first_group_not_all_channels(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    assert last_list.initial(conn) == {'provider_id': 1, 'group_id': 10, 'favourites': False}


def test_default_is_favourites_when_there_are_any(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    channels.set_favourite(conn, 1, 'b', True)
    assert last_list.initial(conn) == last_list.FAVOURITES


def test_saved_group_is_restored(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, {'provider_id': 1, 'group_id': 11, 'favourites': False})
    assert last_list.initial(conn)['group_id'] == 11


def test_saved_group_survives_its_id_changing_on_refresh(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, {'provider_id': 1, 'group_id': 11, 'favourites': False})
    conn.execute("UPDATE channel SET group_id = NULL WHERE group_id = 11")
    conn.execute("DELETE FROM channel_group WHERE id = 11")
    _group(conn, 42, 1, 'Sport', 1)
    conn.execute("UPDATE channel SET group_id = 42 WHERE id = 101")
    assert last_list.initial(conn)['group_id'] == 42


def test_saved_group_that_is_gone_falls_back_to_the_default(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, {'provider_id': 1, 'group_id': 11, 'favourites': False})
    conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00Z' WHERE id = 101")
    assert last_list.initial(conn)['group_id'] == 10


def test_all_channels_picked_explicitly_is_remembered(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, last_list.ALL)
    assert last_list.initial(conn) == last_list.ALL


def test_favourites_saved_and_restored(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, last_list.FAVOURITES)
    assert last_list.load(conn) == last_list.FAVOURITES


def test_saved_provider_is_dropped_when_provider_disabled(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, {'provider_id': 1, 'group_id': None, 'favourites': False})
    assert last_list.load(conn)['provider_id'] == 1
    conn.execute("UPDATE provider SET enabled = 0 WHERE id = 1")
    assert last_list.load(conn) is None


def test_corrupt_saved_value_is_ignored(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    conn.execute("INSERT INTO meta (key, value) VALUES ('guide_last_list', 'not json')")
    assert last_list.load(conn) is None


def test_no_groups_falls_back_to_all(tmp_path):
    conn = _conn(tmp_path)
    _provider(conn, 1)
    _channel(conn, 100, 1, None, 'a')
    assert last_list.initial(conn) == last_list.ALL


def test_channel_group_of_a_channel(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    assert last_list.channel_group(conn, 101) == {'provider_id': 1, 'group_id': 11, 'favourites': False}
    assert last_list.channel_group(conn, 999) is None


def test_saved_hidden_group_is_treated_as_gone(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    last_list.save(conn, {'provider_id': 1, 'group_id': 11, 'favourites': False})
    channels.set_group_hidden(conn, 1, 'Sport', True)
    assert last_list.load(conn) is None
    assert last_list.initial(conn)['group_id'] == 10


def test_channel_in_a_hidden_group_falls_back_to_all_channels(tmp_path):
    conn = _conn(tmp_path)
    _two_groups(conn)
    channels.set_group_hidden(conn, 1, 'Sport', True)
    assert last_list.channel_group(conn, 101) == last_list.ALL
    assert last_list.channel_group(conn, 100)['group_id'] == 10
