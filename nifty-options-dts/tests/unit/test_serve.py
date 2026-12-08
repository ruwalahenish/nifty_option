"""The always-on supervisor: it starts the live runner only in market hours, with the arguments it was given. Offline."""
import contextlib
import io
from unittest import mock

from nifty_live import serve
from tests._base import NoNetworkTestCase


class ServeTests(NoNetworkTestCase):
    def run_once(self, open_now):
        with mock.patch.object(serve, "ThreadingHTTPServer") as server, \
                mock.patch.object(serve.recorder, "in_session", return_value=open_now), \
                mock.patch.object(serve.subprocess, "call") as call, \
                mock.patch.object(serve.time, "sleep", side_effect=KeyboardInterrupt), \
                mock.patch.dict("os.environ", {}, clear=False) as environ, \
                contextlib.redirect_stdout(io.StringIO()):
            environ.pop("DASHBOARD_HOST", None)
            with self.assertRaises(KeyboardInterrupt):
                serve.main(["--config", "my_real_config.json"])
        return server, call

    def test_in_market_hours_it_starts_the_runner_with_the_same_arguments(self):
        server, call = self.run_once(True)
        command = call.call_args[0][0]
        self.assertEqual(command[1:], ["-m", "nifty_live.live_run", "--config", "my_real_config.json"])
        self.assertEqual(server.call_args[0][0][0], "127.0.0.1")           # this computer only unless told otherwise

    def test_outside_market_hours_only_the_dashboard_runs(self):
        _, call = self.run_once(False)
        call.assert_not_called()
