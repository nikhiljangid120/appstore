"""
SPDX-FileCopyrightText: 2026 Nextcloud GmbH and Nextcloud contributors
SPDX-License-Identifier: AGPL-3.0-or-later
"""

import json
import os
import tempfile
from io import StringIO
from unittest.mock import Mock, patch

import requests
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from nextcloudappstore.core.enterprise import subscription_key_digest

ENDPOINT = "https://keys.example.com/api/query/subscriptionkeys"
SECRET = "secret-of-the-store"
POST = "nextcloudappstore.core.management.commands.syncsubscriptionkeys.requests.post"


def answer(body, status=200):
    response = Mock(status_code=status)
    response.json.return_value = body
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError(f"{status} Server Error for url: {ENDPOINT}")
    return response


def keys(count):
    return [f"subscription-key-{number:04}" for number in range(count)]


class SyncSubscriptionKeysTest(SimpleTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "subscription-keys.json")
        settings = override_settings(
            ENTERPRISE_SUBSCRIPTION_KEYS_ENDPOINT=ENDPOINT,
            ENTERPRISE_SUBSCRIPTION_KEYS_FILE=self.path,
            ENTERPRISE_KEY_VALIDATION_API_KEY=SECRET,
        )
        settings.enable()
        self.addCleanup(settings.disable)

    def sync(self, body, *args, status=200):
        output = StringIO()
        with patch(POST, return_value=answer(body, status)) as post:
            call_command("syncsubscriptionkeys", *args, stdout=output)
        return post, output.getvalue()

    def written(self):
        with open(self.path) as file:
            return json.load(file)

    def test_writes_only_the_digests_of_the_keys(self):
        post, output = self.sync(
            {"withValidSubscription": ["key-0000000001", "key-0000000002", "key-0000000001", "", None, 7]}
        )
        post.assert_called_once_with(ENDPOINT, json={"apiKey": SECRET}, timeout=30)
        self.assertEqual(
            sorted([subscription_key_digest("key-0000000001"), subscription_key_digest("key-0000000002")]),
            self.written(),
        )
        with open(self.path) as file:
            self.assertNotIn("key-000000000", file.read())
        self.assertEqual(0o644, os.stat(self.path).st_mode & 0o777)
        self.assertIn("2 subscription keys, written to", output)

    def test_leaves_an_unchanged_file_alone(self):
        self.sync({"withValidSubscription": keys(3)})
        inode = os.stat(self.path).st_ino
        _, output = self.sync({"withValidSubscription": list(reversed(keys(3)))})
        self.assertEqual(inode, os.stat(self.path).st_ino)
        self.assertIn("3 subscription keys, unchanged in", output)

    def test_keeps_the_file_when_the_answer_is_not_a_list_of_keys(self):
        self.sync({"withValidSubscription": keys(3)})
        before = self.written()
        for body, status in (
            ({"withValidSubscription": keys(5)}, 403),
            ({"withValidSubscription": keys(5)}, 500),
            ({}, 200),
            ({"withValidSubscription": "subscription-key-0001"}, 200),
            (["subscription-key-0001"], 200),
        ):
            with self.subTest(body=body, status=status), self.assertRaises(CommandError) as raised:
                self.sync(body, status=status)
            self.assertNotIn(SECRET, str(raised.exception))
            self.assertEqual(before, self.written())

    def test_keeps_the_file_when_the_endpoint_cannot_be_reached_or_answers_no_json(self):
        self.sync({"withValidSubscription": keys(3)})
        before = self.written()
        not_json = answer(None)
        not_json.json.side_effect = ValueError("Expecting value")
        for patched in (
            {"side_effect": requests.ConnectionError("connection refused")},
            {"side_effect": requests.Timeout("timed out")},
            {"return_value": not_json},
        ):
            with self.subTest(patched=patched), patch(POST, **patched), self.assertRaises(CommandError):
                call_command("syncsubscriptionkeys", stdout=StringIO())
            self.assertEqual(before, self.written())

    def test_writes_no_keys_only_with_force(self):
        with self.assertRaisesMessage(CommandError, "No subscription keys"):
            self.sync({"withValidSubscription": []})
        self.assertFalse(os.path.exists(self.path))
        self.sync({"withValidSubscription": []}, "--force")
        self.assertEqual([], self.written())

    def test_writes_less_than_half_of_the_keys_only_with_force(self):
        self.sync({"withValidSubscription": keys(10)})
        with self.assertRaisesMessage(CommandError, "4 subscription keys instead of 10"):
            self.sync({"withValidSubscription": keys(4)})
        self.assertEqual(10, len(self.written()))
        self.sync({"withValidSubscription": keys(5)})
        self.assertEqual(5, len(self.written()))
        self.sync({"withValidSubscription": keys(2)}, "--force")
        self.assertEqual(2, len(self.written()))

    def test_replaces_a_file_that_is_not_a_list_of_digests(self):
        with open(self.path, "w") as file:
            file.write("not json")
        self.sync({"withValidSubscription": keys(1)})
        self.assertEqual([subscription_key_digest("subscription-key-0000")], self.written())

    def test_needs_the_settings_and_an_existing_directory(self):
        for name in (
            "ENTERPRISE_SUBSCRIPTION_KEYS_ENDPOINT",
            "ENTERPRISE_SUBSCRIPTION_KEYS_FILE",
            "ENTERPRISE_KEY_VALIDATION_API_KEY",
        ):
            with self.subTest(name=name), override_settings(**{name: ""}), self.assertRaises(CommandError):
                self.sync({"withValidSubscription": keys(1)})
        with (
            override_settings(ENTERPRISE_SUBSCRIPTION_KEYS_FILE=os.path.join(self.path, "missing", "keys.json")),
            self.assertRaisesMessage(CommandError, "does not exist"),
        ):
            self.sync({"withValidSubscription": keys(1)})
