"""Cassandra host selection for the Docker dashboard and local runs."""
import os
import unittest
from unittest.mock import patch

import pm.marketstore as marketstore


class CassandraHostTests(unittest.TestCase):
    def setUp(self):
        marketstore._CACHED_HOST = None

    def tearDown(self):
        marketstore._CACHED_HOST = None

    def test_environment_override_is_kept(self):
        with patch.dict(os.environ, {"OP_CASSANDRA_HOST": "cassandra.internal"}):
            self.assertEqual(marketstore.cassandra_host(), "cassandra.internal")

    def test_docker_gateway_is_preferred_when_it_accepts_cassandra(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OP_CASSANDRA_HOST", None)
            with patch.object(marketstore, "_cassandra_accepts", side_effect=lambda host: host == "host.docker.internal"):
                self.assertEqual(marketstore.cassandra_host(), "host.docker.internal")

    def test_localhost_is_used_when_the_docker_gateway_refuses_cassandra(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OP_CASSANDRA_HOST", None)
            with patch.object(marketstore, "_cassandra_accepts", side_effect=lambda host: host == "127.0.0.1"):
                self.assertEqual(marketstore.cassandra_host(), "127.0.0.1")
