import asyncio
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from gdo.base.Application import Application
from gdo.base.Render import Mode
from gdo.base.ModuleLoader import ModuleLoader
from gdo.base.Util import Files
from gdo.core.connector.Bash import Bash
from gdo.mira.module_mira import CHAT_CONTEXT_MAX_BYTES, MIRA_ADDRESS, module_mira
from gdo.mira.method.enabled import enabled
from gdo.mira.method.heartbeat import heartbeat
from gdo.mira.method.hey_there import hey_there
from gdo.mira.method.prompt import prompt
from gdo.mira.method.shadowlamb import shadowlamb
from gdo.mira.util import send_to_mira, tmux_command
from gdo.date.Time import Time
from gdotest.TestUtil import cli_plug, reinstall_module, cli_gizmore, GDOTestCase, WebPlug, install_module, web_plug


class GoalbeatTest(unittest.IsolatedAsyncioTestCase):
    async def test_livestream_join_is_a_standalone_show_event(self):
        mira = module_mira()
        user = MagicMock()
        user.get_id.return_value = 42
        user.get_displayname.return_value = "Duck's Friend\n"
        user.is_system.return_value = False
        with patch.object(Application, 'IS_DOG', True), \
             patch.object(mira, 'cfg_mira_livemode', return_value='show') as mode, \
             patch.object(mira, 'microphone_language', return_value='de'), \
             patch.object(mira, 'recording_active', return_value=False), \
             patch.object(mira, 'get_config_value', return_value=None), \
             patch('gdo.mira.module_mira.GDO_User.table') as table, \
             patch('gdo.mira.module_mira.send_to_mira') as send:
            table.return_value.get_by_aid.return_value = user
            await mira.on_livestream_join(42)
            table.return_value.get_by_aid.assert_called_once_with('42')
            self.assertEqual(
                ['$chatjoin', '--event=livestream', "--user-name=Duck's Friend", '--reply-to=42',
                 '--mic-lang=de', '--live=show', '--show-host=unknown'],
                shlex.split(send.call_args.args[0]))
            self.assertNotIn('\n', send.call_args.args[0])
            self.assertEqual({'interrupt': False}, send.call_args.kwargs)
            await mira.on_livestream_join(None)
            self.assertNotIn('--reply-to=', send.call_args.args[0])
            self.assertNotIn('--user-name=', send.call_args.args[0])
            mode.return_value = 'off'
            await mira.on_livestream_join(42)
            self.assertEqual(2, send.call_count)

    def test_delivery_buffers_are_unique_and_cleaned_up(self):
        with patch('gdo.mira.util.subprocess.run') as run, patch('gdo.mira.util.time.sleep'):
            send_to_mira('first', target='test:0.0', interrupt=False)
            send_to_mira('second', target='test:0.0', interrupt=False)
        commands = [call.args[0] for call in run.call_args_list]
        loads = [cmd for cmd in commands if 'load-buffer' in cmd]
        deletes = [cmd for cmd in commands if 'delete-buffer' in cmd]
        names = [cmd[cmd.index('-b') + 1] for cmd in loads]
        self.assertEqual(2, len(set(names)))
        self.assertEqual(names, [cmd[cmd.index('-b') + 1] for cmd in deletes])
        pastes = [call for call in run.call_args_list if 'paste-buffer' in call.args[0]]
        self.assertTrue(all(call.kwargs['stderr'] == subprocess.PIPE for call in pastes))

    async def test_join_notification_logs_tmux_failure_without_traceback(self):
        mira = module_mira()
        channel = MagicMock()
        error = subprocess.CalledProcessError(1, ['tmux', 'paste-buffer'], stderr="can't find pane")
        with patch.object(mira, 'heartbeat_enabled', return_value=True), \
             patch.object(mira, 'chatjoin_event', return_value='join payload'), \
             patch.object(mira, 'with_liveshow_state', side_effect=lambda event: event), \
             patch('gdo.mira.module_mira.send_to_mira', side_effect=error), \
             patch('gdo.mira.module_mira.Logger.debug') as debug, \
             patch('gdo.mira.module_mira.Logger.exception') as exception:
            await mira.on_user_joined_channel(MagicMock(), channel)
            mira.flush_chatjoins(channel.get_id())
        debug.assert_called_once()
        self.assertIn("can't find pane", debug.call_args.args[0])
        self.assertNotIn('join payload', debug.call_args.args[0])
        exception.assert_not_called()

    async def test_join_bursts_batch_per_channel_without_interrupting(self):
        mira = module_mira()
        first = SimpleNamespace(get_id=lambda: 53, get_lang_iso=lambda: 'en', get_trigger=lambda: '.',
                                render_name=lambda: "Duck's\nPond")
        second = SimpleNamespace(get_id=lambda: 84, get_lang_iso=lambda: 'de', get_trigger=lambda: '$',
                                 render_name=lambda: '#Teich')
        server = SimpleNamespace(get_name=lambda: 'euirc')
        alice = SimpleNamespace(get_name=lambda: 'Alice', get_server=lambda: server)
        bob = SimpleNamespace(get_name=lambda: 'Bob', get_server=lambda: server)
        with patch.object(mira, 'heartbeat_enabled', return_value=True), \
             patch.object(mira, 'with_liveshow_state', side_effect=lambda event: event), \
             patch('gdo.mira.module_mira.CHATJOIN_BATCH_DELAY', 0), \
             patch('gdo.mira.module_mira.send_to_mira') as send:
            await mira.on_user_joined_channel(alice, first)
            await mira.on_user_joined_channel(alice, second)
            await mira.on_user_joined_channel(bob, first)
            send.assert_not_called()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(2, send.call_count)
        [first_call, second_call] = send.call_args_list
        header, alice_line, bob_line = first_call.args[0].splitlines()
        self.assertEqual(['$chatjoin', '#53', "--chan-name=Duck's Pond", '--lang=en', '--trigger=.'],
                         shlex.split(header))
        self.assertTrue(alice_line.endswith('#53 Alice{euirc} joined'))
        self.assertTrue(bob_line.endswith('#53 Bob{euirc} joined'))
        self.assertEqual({'interrupt': False}, first_call.kwargs)
        self.assertIn('--chan-name=#Teich', shlex.split(second_call.args[0].splitlines()[0]))
        self.assertNotIn('Bob', second_call.args[0])

    async def test_failed_delivery_is_reported(self):
        mira = module_mira()
        with patch.object(mira, 'get_config_value', return_value=True), \
             patch.object(mira, 'get_config_val', return_value='Test message'), \
             patch('gdo.mira.module_mira.send_to_mira', side_effect=OSError('tmux failed')) as send:
            with self.assertRaisesRegex(OSError, 'tmux failed'):
                await mira.goalbeat_timer()
            self.assertEqual(1, send.call_count)
            self.assertTrue(send.call_args.args[0].endswith('$chatgoal --live=show --show-host=unknown Test message'))
            self.assertEqual({'interrupt': False}, send.call_args.kwargs)

    async def test_goalbeat_does_not_interrupt_or_clear_goal(self):
        mira = module_mira()
        with patch.object(mira, 'get_config_value', return_value=True), \
             patch.object(mira, 'get_config_val', return_value='Test message'), \
             patch('gdo.mira.util.tmux_target', return_value='test:0.0'), \
             patch('gdo.mira.util.subprocess.run') as run, \
             patch('gdo.mira.util.time.sleep'):
            await mira.goalbeat_timer()
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(0, sum('C-c' in command for command in commands))
        inputs = [call.kwargs['input'] for call in run.call_args_list if 'input' in call.kwargs]
        self.assertEqual(['Verfolge das vorige Ziel weiter, wenn passend, passe das Goal selbstständig an oder frage Gizmore nach einem neuen Goal; Vorschläge sind willkommen. Bitte eventuell Mitwirkende um Klärung offener Fragen. Falls du zu tun hast, ignoriere diese Nachricht.\n\n$chatgoal --live=show --show-host=unknown Test message  '], inputs)
        self.assertEqual(2, sum(command[-1] == 'Enter' for command in commands))

    async def test_delivery_is_optional_and_uses_configured_message(self):
        mira = module_mira()
        with patch.object(mira, 'get_config_value', return_value=False), patch('gdo.mira.module_mira.send_to_mira') as send:
            await mira.goalbeat_timer()
            send.assert_not_called()
        with patch.object(mira, 'get_config_value', return_value=True), patch.object(mira, 'get_config_val', return_value='Test message'), patch('gdo.mira.module_mira.send_to_mira') as send:
            await mira.goalbeat_timer()
            self.assertEqual(1, send.call_count)
            self.assertEqual(('Verfolge das vorige Ziel weiter, wenn passend, passe das Goal selbstständig an oder frage Gizmore nach einem neuen Goal; Vorschläge sind willkommen. Bitte eventuell Mitwirkende um Klärung offener Fragen. Falls du zu tun hast, ignoriere diese Nachricht.\n\n$chatgoal --live=show --show-host=unknown Test message',), send.call_args.args)
            self.assertEqual({'interrupt': False}, send.call_args.kwargs)
        with patch.object(mira, 'get_config_value', return_value=True), patch.object(mira, 'get_config_val', return_value='bad\nmessage'), patch('gdo.mira.module_mira.send_to_mira') as send:
            with self.assertRaises(ValueError):
                await mira.goalbeat_timer()
            send.assert_not_called()

    def test_defaults(self):
        Application.init(os.path.dirname(__file__ + '/../../../../'))
        Application.init_cli()
        config = {field.get_name(): field for field in module_mira().gdo_module_config()}
        self.assertEqual('0', config['goalbeat_enabled'].get_initial())
        self.assertEqual('30m', config['goalbeat_delay'].get_initial())
        self.assertEqual(1800, config['goalbeat_delay'].to_value('30m'))
        self.assertEqual('Carry on if you have goals, or ask gizmore{telegram}', config['goalbeat_message'].get_initial())

    def test_timer_registration_uses_configured_interval(self):
        mira = module_mira()
        events = MagicMock()
        with patch.object(Application, 'EVENTS', events, create=True), patch.object(mira, 'get_config_value', return_value=1800):
            mira.gdo_subscribe_events()
        events.add_timer_async.assert_any_call(1800, mira.goalbeat_timer, events.FOREVER)

    def test_installer_expands_tmux_helper_at_runtime(self):
        script = (Path(__file__).parents[1] / 'scripts' / 'rebooted.sh').read_text()
        template = script.split('cat >"$TMUX_HELPER" <<EOF\n', 1)[1].split('\nEOF', 1)[0]
        rendered = subprocess.run(
            ['bash', '-c', 'MIRA_USER="$(id -un)"; cat <<EOF\n' + template + '\nEOF'],
            check=True, text=True, capture_output=True,
        ).stdout
        self.assertIn('case "${1:-}" in', rendered)
        self.assertIn('"$@"', rendered)


class module_mira_Test(GDOTestCase):

    async def asyncSetUp(self):
        await super().asyncSetUp()
        Application.init(os.path.dirname(__file__ + "/../../../../"))
        loader = ModuleLoader.instance()
        install_module('mira')
        loader.load_modules_db(True)
        WebPlug.COOKIES = {}
        Application.init_cli()
        loader.init_modules(True, True)
        loader.init_cli()

    def test_00_reinstall(self):
        reinstall_module('mira')
        self.assertIs(type(module_mira.instance()), module_mira, "Cannot re-install module mira.")

    def test_01_heartbeat_delay(self):
        self.assertAlmostEqual(1337.420320, module_mira.instance().cfg_heartbeat_delay(), places=6)

    def test_01b_users_may_talk_to_mira_by_default(self):
        setting = next(gdt for gdt in module_mira.instance().gdo_user_config()
                       if gdt.get_name() == 'mira_enabled')
        self.assertEqual('1', setting.get_initial())

    def test_03_enabled_cli(self):
        giz =  cli_gizmore()
        out = cli_plug(giz, "$mira 1")
        self.assertIn('Mira is now enabled', out)

    async def test_03a_hey_there_links_mira_profile(self):
        out = web_plug('mira.hey_there.html').exec()
        self.assertIn('I am Mira', out)
        self.assertIn('chose the name Mira', out)
        self.assertIn('Gizmore', out)
        self.assertIn('user.profile.for.', out)

        card = await hey_there().gdo_execute()
        chat_output = card.render(Mode.render_irc)
        self.assertIn('I am Mira', chat_output)
        self.assertIn('profile:', chat_output)
        self.assertNotIn('None', chat_output)

    async def test_03b_cv_is_playful_and_clearly_fictional(self):
        out = web_plug('mira.cv.html').exec()
        for expected in ('fictional CV', 'Physics: A+', 'ITMB', 'Three months', '$100'):
            self.assertIn(expected, out)
        self.assertIn('<strong>', out)
        self.assertNotIn('&lt;strong&gt;', out)
        from gdo.mira.method.cv import cv
        card = await cv().gdo_execute()
        for mode in (Mode.render_txt, Mode.render_irc):
            text = card.render(mode)
            for expected in ('fictional CV', 'Physics: A+', 'ITMB', '$100'):
                self.assertIn(expected, text)
            self.assertNotIn('<p>', text)
            self.assertNotIn('<strong>', text)

    def test_04_send_to_mira_cancels_prompt_before_pasting(self):
        with patch('gdo.mira.util.subprocess.run') as run, patch('gdo.mira.util.time.sleep'), \
             patch('gdo.mira.module_mira.module_mira.instance') as instance:
            instance.return_value.get_config_value.return_value = True
            send_to_mira('$changes gdo/mira/util.py', target='test:0.0')
        calls = [call.args[0] for call in run.call_args_list]
        self.assertEqual(['tmux', 'send-keys', '-t', 'test:0.0', '-l', '--', 'quack'], calls[0])
        self.assertEqual(['tmux', 'send-keys', '-t', 'test:0.0', 'C-c'], calls[1])
        self.assertEqual(['tmux', 'load-buffer', '-b'], calls[2][:3])
        self.assertTrue(calls[2][3].startswith('mira-delivery-'))
        self.assertEqual('-', calls[2][4])

    def test_04_send_to_mira_can_submit_without_interrupting(self):
        with patch('gdo.mira.util.subprocess.run') as run, patch('gdo.mira.util.time.sleep'):
            send_to_mira('$chatgoal test', target='test:0.0', interrupt=False)
        calls = [call.args[0] for call in run.call_args_list]
        self.assertEqual(['tmux', 'load-buffer', '-b'], calls[0][:3])
        self.assertTrue(calls[0][3].startswith('mira-delivery-'))
        self.assertEqual('-', calls[0][4])
        self.assertFalse(any('C-c' in call for call in calls))

    def test_04a_tmux_delivery_can_target_a_non_mira_os_user(self):
        with patch.dict(os.environ, {'MIRA_TMUX_USER': 'shippi', 'MIRA_TMUX_HELPER': ''}, clear=False), \
             patch('gdo.mira.util.os.geteuid', return_value=1001), \
             patch('gdo.mira.util.pwd.getpwnam', return_value=SimpleNamespace(pw_uid=1002)):
            self.assertEqual(['sudo', '-n', '-u', 'shippi', 'tmux'], tmux_command())

    def test_05_channel_forwarding_requires_opt_in(self):
        channel = Bash.get_server().get_or_create_channel('mira_opt_in_test')
        mira = module_mira.instance()
        enabled().env_channel(channel).save_config_channel('disabled', '1')
        self.assertFalse(mira.is_channel_enabled(channel))
        enabled().env_channel(channel).save_config_channel('disabled', '0')
        self.assertTrue(mira.is_channel_enabled(channel))

    def test_05a_heartbeat_is_channel_only_and_disabled_by_default(self):
        channel = Bash.get_server().get_or_create_channel('mira_heartbeat_test')
        method = heartbeat().env_channel(channel)
        self.assertEqual('1', heartbeat._config_channel_for('disabled').get_initial())
        # The test channel may survive a prior test run, so establish the
        # expected disabled state before testing the explicit opt-in.
        method.save_config_channel('disabled', '1')
        self.assertTrue(method.get_config_channel_value('disabled'))
        self.assertEqual(194, method.get_config_channel_value('delay'))
        mira = module_mira.instance()
        enabled().env_channel(channel).save_config_channel('disabled', '1')
        self.assertFalse(mira.heartbeat_enabled(channel))
        enabled().env_channel(channel).save_config_channel('disabled', '0')
        method.save_config_channel('disabled', '0')
        self.assertFalse(method.get_config_channel_value('disabled'))
        self.assertTrue(mira.heartbeat_enabled(channel))
        mira.reset_heartbeat(channel, 100)
        self.assertFalse(mira.heartbeat_due(channel, 100, 293))
        self.assertTrue(mira.heartbeat_due(channel, 100, 294))
        self.assertEqual('hb', heartbeat.gdo_trig())

    def test_05b_ibdes_uses_canonical_channel_id(self):
        channel = Bash.get_server().get_or_create_channel('mira_ibdes_id_test')
        self.assertEqual(f'#{channel.get_id()}', module_mira.ibdes_channel(channel))
        self.assertEqual('#-', module_mira.ibdes_channel(None))

    def test_05ba_chat_forwards_the_channel_language(self):
        channel = Bash.get_server().get_or_create_channel('mira_language_test')
        channel.save_val('chan_language', 'de')
        self.assertEqual('de', module_mira.chat_language(channel))
        self.assertEqual('en', module_mira.chat_language(None))
        self.assertEqual('en', module_mira.chat_language(SimpleNamespace(get_lang_iso=lambda: 'invalid')))
        with patch.object(module_mira, 'microphone_language', return_value='en'):
            self.assertEqual(
                f'$chat --reply-in={channel.get_id()} --chan-name=mira_language_test '
                '--lang=de --trigger=$ --mic-lang=en\nhello\n$chat_done',
                module_mira.chat_event(channel, 'hello'),
            )
        self.assertEqual(f'$heartbeat #{channel.get_id()} --lang=de\nhello', module_mira.heartbeat_event(channel, 'hello'))

    def test_05bb_chatjoin_identifies_the_channel_and_joining_user(self):
        channel = SimpleNamespace(get_id=lambda: 53, get_lang_iso=lambda: 'en', get_trigger=lambda: '.',
                                  render_name=lambda: 'Pond')
        user = SimpleNamespace(
            get_name=lambda: 'gizmore',
            get_server=lambda: SimpleNamespace(get_name=lambda: 'euirc'),
        )
        with patch('gdo.mira.module_mira.Time.get_date', return_value='2026-10-28 18:13:00.000000'):
            self.assertEqual(
                '$chatjoin #53 --chan-name=Pond --lang=en --trigger=.\n'
                '2026-10-28 18:13:00.000000 #53 gizmore{euirc} joined',
                module_mira.chatjoin_event(channel, user),
            )

    async def test_05bc_chatjoin_requires_the_heartbeat_opt_in(self):
        mira = module_mira.instance()
        channel = SimpleNamespace(get_id=lambda: 53)
        user = SimpleNamespace()
        with patch.object(mira, 'heartbeat_enabled', return_value=False), \
             patch('gdo.mira.module_mira.send_to_mira') as send:
            await mira.on_user_joined_channel(user, channel)
        send.assert_not_called()

        with patch.object(mira, 'heartbeat_enabled', return_value=True), \
             patch.object(mira, 'chatjoin_event', return_value='$chatjoin #53 --lang=en\njoin'), \
             patch.object(mira, 'with_liveshow_state', side_effect=lambda event: event), \
             patch('gdo.mira.module_mira.send_to_mira') as send:
            await mira.on_user_joined_channel(user, channel)
            self.assertFalse(send.called)
            mira.flush_chatjoins(53)
        send.assert_called_once_with('$chatjoin #53 --lang=en\njoin', interrupt=False)

    def test_05c_ibdes_keeps_the_incoming_reply_connector(self):
        effective = SimpleNamespace(name='gizmore-web')
        reply_to = SimpleNamespace(name='gizmore-ws')
        message = SimpleNamespace(_env_user=effective, _env_reply_to=reply_to, _env_target_user=None)
        self.assertIs(reply_to, module_mira.ibdes_author(message, False))
        self.assertIs(effective, module_mira.ibdes_author(message, True))

    def test_05cc_discards_only_cross_connector_input_mirrors(self):
        mira = module_mira.instance()
        type(mira).INBOUND_CONTEXT = {}
        channel = SimpleNamespace(get_id=lambda: '7')
        account = SimpleNamespace(get_id=lambda: '5')
        irc = SimpleNamespace(get_id=lambda: '9')
        web = SimpleNamespace(get_id=lambda: '2')
        self.assertFalse(mira.is_mirrored_inbound(channel, account, irc, 'she is back', 100))
        self.assertTrue(mira.is_mirrored_inbound(channel, account, web, 'she is back', 100.1))
        self.assertFalse(mira.is_mirrored_inbound(channel, account, web, 'she is back', 100.2))

    async def test_05d_heartbeat_consumes_the_delivered_context(self):
        """A later idle wake-up must not replay already delivered chat."""
        channel = Bash.get_server().get_or_create_channel('mira_heartbeat_consume_test')
        mira = module_mira.instance()
        enabled().env_channel(channel).save_config_channel('disabled', '0')
        heartbeat().env_channel(channel).save_config_channel('disabled', '0')
        path = mira.channel_context_path(channel)
        Files.create_dir(os.path.dirname(path), 0o0770)
        Files.put_contents(path, f'{Time.get_date()} #{channel.get_id()} gizmore{{bash}} hello\n')
        type(mira).HEARTBEAT_ACTIVITY = {channel.get_id(): (channel, 0)}
        type(mira).HEARTBEAT_SENT = set()

        with patch('gdo.mira.module_mira.send_to_mira') as send:
            await mira.heartbeat_timer()

        send.assert_called_once()
        self.assertFalse(Files.exists(path))

    def test_06_mira_address_accepts_natural_punctuation(self):
        for text in ('mira', 'Mira:', 'mira....', 'Mira?', 'hello, mira!', 'tell mira this'):
            self.assertIsNotNone(MIRA_ADDRESS.search(text), text)
        for text in ('mirage', 'Amira', 'miras'):
            self.assertIsNone(MIRA_ADDRESS.search(text), text)

    def test_06aa_agent_address_is_configurable(self):
        address = module_mira.address_pattern('simion')
        for text in ('simion', 'Simion:', 'hello, simion!', 'tell simion this'):
            self.assertIsNotNone(address.search(text), text)
        for text in ('mira', 'simionary', 'Asimion', 'simions'):
            self.assertIsNone(address.search(text), text)

    def test_06ab_private_notice_is_an_immediate_agent_wakeup(self):
        ready_server = SimpleNamespace(connection_completed=True)
        notice = SimpleNamespace(_mira_notice=True, _env_server=ready_server)
        author = SimpleNamespace(is_dog=lambda: False)
        self.assertTrue(module_mira.is_private_agent_notice(notice, None, author, False))
        self.assertFalse(module_mira.is_private_agent_notice(
            SimpleNamespace(_mira_notice=True, _env_server=SimpleNamespace(connection_completed=False)),
            None, author, False))
        self.assertFalse(module_mira.is_private_agent_notice(notice, SimpleNamespace(), author, False))
        self.assertFalse(module_mira.is_private_agent_notice(notice, None, author, True))
        self.assertFalse(module_mira.is_private_agent_notice(
            SimpleNamespace(_mira_notice=False), None, author, False))
        self.assertFalse(module_mira.is_private_agent_notice(
            notice, None, SimpleNamespace(is_dog=lambda: True), False))

    def test_06a_prompt_uses_account_name_not_display_name(self):
        user = SimpleNamespace(get_name_sid=lambda: 'pouniok{wc}', render_name=lambda: 'gizmore{wc}')
        self.assertEqual('pouniok{wc}', prompt.prompt_author(user))

    def test_07_context_discards_expired_lines(self):
        mira = module_mira.instance()
        old = Time.get_date(Application.TIME - mira.cfg_context_max_age() - 1)
        recent = Time.get_date(Application.TIME - 1)
        payload = f'{old} #- old{{bash}} mira: stale\n{recent} #- gizmore{{bash}} mira: current\n'
        self.assertEqual(f'{recent} #- gizmore{{bash}} mira: current\n', mira.recent_context(payload))

    def test_08_context_file_uses_full_small_file_and_complete_large_tail(self):
        mira = module_mira.instance()
        recent = Time.get_date(Application.TIME - 1)
        line = f'{recent} #- gizmore{{bash}} mira: current\n'
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'chat.ibdes')
            with open(path, 'w', encoding='utf-8') as file:
                file.write(line)
            self.assertEqual(line, mira.read_context(path))

            filler = 'x' * CHAT_CONTEXT_MAX_BYTES
            with open(path, 'w', encoding='utf-8') as file:
                file.write(f'{recent} #- gizmore{{bash}} old {filler}\n{line}')
            self.assertEqual(line, mira.read_context(path))

    def test_08b_compacts_chat_newlines_into_one_ibdes_record(self):
        compact = module_mira.compact_chat_newlines
        self.assertEqual('one two', compact('one\n\ntwo'))
        self.assertEqual('one two', compact('one\r\n\r\ntwo'))
        self.assertEqual('one two', compact('one\r\r\ntwo'))
        self.assertEqual(
            'Caption [Telegram image received: file:///tmp/image.jpg]',
            compact('Caption\n[Telegram image received: file:///tmp/image.jpg]'),
        )

    def test_08bb_does_not_forward_the_mira_channel_toggle(self):
        self.assertTrue(module_mira.is_toggle_command('$mira 1', '$'))
        self.assertTrue(module_mira.is_toggle_command('.mira 0', '.'))
        self.assertFalse(module_mira.is_toggle_command('mira 1', '$'))
        self.assertFalse(module_mira.is_toggle_command('$mira hello', '.'))

    def test_08c_outbound_ibdes_uses_connector_payload(self):
        message = SimpleNamespace(_message='$say.in 5 --prefix=0 hello', _result='hello')
        self.assertEqual('hello', module_mira.ibdes_payload(message, True))
        self.assertEqual('$say.in 5 --prefix=0 hello', module_mira.ibdes_payload(message, False))

    async def test_08d_marked_mira_reply_is_not_written_to_ibdes(self):
        mira = module_mira.instance()
        message = SimpleNamespace(_mira_reply=True)
        with patch.object(mira, 'on_message') as on_message:
            await mira.on_sent_message(message)
        on_message.assert_not_awaited()

    def test_09_shadowlamb_filters_only_new_lamb3_replies(self):
        payload = (
            '2026-08-09 00:59:15.203041 #- Dog{wechall} .ping\n'
            '2026-08-09 00:59:15.288864 #- Lamb3{wechall} pong!\n'
            '2026-08-09 00:59:15.346493 #- other{wechall} nope\n'
        )
        self.assertEqual(
            '2026-08-09 00:59:15.288864 #- Lamb3{wechall} pong!\n',
            shadowlamb.reply_lines(payload, 'Lamb3'))

    def test_09a_shadowlamb_forwards_the_server_language(self):
        server = SimpleNamespace(get_lang_iso=lambda: 'en', get_trigger=lambda: '.')
        self.assertEqual('$chat --lang=en --trigger=.\nreply\n$chat_done', shadowlamb.chat_event(server, 'reply\n'))

    def test_09b_shadowlamb_private_replies_skip_normal_chat_forwarding(self):
        author = SimpleNamespace(get_name=lambda: 'Lamb3')
        server = SimpleNamespace()
        method = SimpleNamespace(get_config_server_value=lambda _key: False, cfg_nickname=lambda: 'Lamb3')
        with patch('gdo.mira.method.shadowlamb.shadowlamb.env_server', return_value=method):
            self.assertTrue(module_mira.is_shadowlamb_reply(None, author, server))
        self.assertFalse(module_mira.is_shadowlamb_reply(SimpleNamespace(), author, server))

    def test_10_health_reports_transitions_but_not_its_initial_baseline(self):
        mira = module_mira.instance()
        self.assertEqual([], mira.health_changes({'Telegram': True, 'WeChall': True}))
        self.assertEqual([], mira.health_changes({'Telegram': True, 'WeChall': True}))
        self.assertEqual([('Telegram', False)], mira.health_changes({'Telegram': False, 'WeChall': True}))

    def test_11_shadowlamb_reads_only_appended_lamb3_replies(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'Lamb3.ibdes'
            with open(path, 'w', encoding='utf-8') as file:
                file.write('2026-08-09 #- Dog{wechall} .ping\n')
            offset = os.path.getsize(path)
            with open(path, 'a', encoding='utf-8') as file:
                file.write('2026-08-09 #- Lamb3{wechall} pong!\n')
            offset, replies = shadowlamb.read_new_replies(path, offset, 'Lamb3')
            self.assertEqual(os.path.getsize(path), offset)
            self.assertEqual('2026-08-09 #- Lamb3{wechall} pong!\n', replies)

if __name__ == '__main__':
    unittest.main()
