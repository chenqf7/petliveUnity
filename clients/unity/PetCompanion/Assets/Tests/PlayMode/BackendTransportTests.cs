using System.Text;
using NUnit.Framework;
using PetCompanion.Runtime;

namespace PetCompanion.Tests
{
    public sealed class BackendTransportTests
    {
        [Test]
        public void ProtocolSoftLimitDoesNotExceedHardByteLimit()
        {
            Assert.That(
                BackendProtocol.MaximumResponseCharacters,
                Is.LessThanOrEqualTo(
                    BackendProtocol.MaximumResponseBytes
                )
            );
            Assert.That(
                BackendProtocol.MaximumResponseBytes,
                Is.EqualTo(64 * 1024)
            );
        }

        [Test]
        public void BoundedResponseReassemblesChunkedUtf8()
        {
            var expected = "猫🐾";
            var encoded = Encoding.UTF8.GetBytes(expected);
            var first = new byte[1];
            var remaining = new byte[encoded.Length - 1];
            first[0] = encoded[0];
            System.Buffer.BlockCopy(
                encoded,
                1,
                remaining,
                0,
                remaining.Length
            );
            var buffer = new BoundedResponseBuffer(32);

            Assert.That(
                buffer.TryAppend(first, first.Length),
                Is.True
            );
            Assert.That(
                buffer.TryAppend(remaining, remaining.Length),
                Is.True
            );
            Assert.That(
                buffer.TryGetUtf8(out var responseText),
                Is.True
            );
            Assert.That(responseText, Is.EqualTo(expected));
        }

        [Test]
        public void BoundedResponseAcceptsExactByteLimit()
        {
            var payload = new byte[
                BackendProtocol.MaximumResponseBytes
            ];
            for (var index = 0; index < payload.Length; index++)
            {
                payload[index] = (byte)'a';
            }
            var buffer = new BoundedResponseBuffer(
                BackendProtocol.MaximumResponseBytes
            );

            Assert.That(
                buffer.TrySetDeclaredLength(
                    (ulong)payload.Length
                ),
                Is.True
            );
            Assert.That(
                buffer.TryAppend(payload, payload.Length),
                Is.True
            );
            Assert.That(buffer.IsRejected, Is.False);
            Assert.That(
                buffer.TryGetUtf8(out var responseText),
                Is.True
            );
            Assert.That(
                responseText.Length,
                Is.EqualTo(BackendProtocol.MaximumResponseBytes)
            );
        }

        [Test]
        public void BoundedResponseOverflowIsIrrecoverable()
        {
            var buffer = new BoundedResponseBuffer(
                BackendProtocol.MaximumResponseBytes
            );
            var exact = new byte[
                BackendProtocol.MaximumResponseBytes
            ];
            var extra = Encoding.UTF8.GetBytes("x");

            Assert.That(
                buffer.TryAppend(exact, exact.Length),
                Is.True
            );
            Assert.That(
                buffer.TryAppend(extra, extra.Length),
                Is.False
            );
            Assert.That(buffer.IsRejected, Is.True);
            Assert.That(
                buffer.TryAppend(new byte[0], 0),
                Is.False
            );
            Assert.That(
                buffer.TryGetUtf8(out var responseText),
                Is.False
            );
            Assert.That(
                responseText,
                Is.EqualTo(string.Empty)
            );
        }

        [Test]
        public void BoundedResponseRejectsOversizedDeclaredLength()
        {
            var buffer = new BoundedResponseBuffer(4);

            Assert.That(
                buffer.TrySetDeclaredLength(5),
                Is.False
            );
            Assert.That(buffer.IsRejected, Is.True);
            Assert.That(
                buffer.TryAppend(new byte[] { 1 }, 1),
                Is.False
            );
        }

        [Test]
        public void BoundedResponseRejectsBytesBeyondDeclaredLength()
        {
            var buffer = new BoundedResponseBuffer(8);
            var payload = Encoding.UTF8.GetBytes("test");

            Assert.That(
                buffer.TrySetDeclaredLength(3),
                Is.True
            );
            Assert.That(
                buffer.TryAppend(payload, payload.Length),
                Is.False
            );
            Assert.That(buffer.IsRejected, Is.True);
        }

        [Test]
        public void BoundedResponseRejectsInvalidUtf8()
        {
            var buffer = new BoundedResponseBuffer(4);
            var invalidUtf8 = new byte[] { 0xc3, 0x28 };

            Assert.That(
                buffer.TryAppend(
                    invalidUtf8,
                    invalidUtf8.Length
                ),
                Is.True
            );
            Assert.That(
                buffer.TryGetUtf8(out var responseText),
                Is.False
            );
            Assert.That(buffer.IsRejected, Is.True);
            Assert.That(
                responseText,
                Is.EqualTo(string.Empty)
            );
        }

        [Test]
        public void RequestGenerationStartsCurrent()
        {
            var gate = new RequestGenerationGate();

            var generation = gate.Begin();

            Assert.That(generation, Is.Not.EqualTo(0));
            Assert.That(gate.IsCurrent(generation), Is.True);
        }

        [Test]
        public void NewRequestInvalidatesPreviousGeneration()
        {
            var gate = new RequestGenerationGate();
            var first = gate.Begin();

            var second = gate.Begin();

            Assert.That(gate.IsCurrent(first), Is.False);
            Assert.That(gate.IsCurrent(second), Is.True);
        }

        [Test]
        public void ExplicitInvalidationRejectsCurrentGeneration()
        {
            var gate = new RequestGenerationGate();
            var generation = gate.Begin();

            gate.Invalidate();

            Assert.That(gate.IsCurrent(generation), Is.False);
        }
    }
}
