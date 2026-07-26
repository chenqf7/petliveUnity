using System;
using System.Text;

namespace PetCompanion.Runtime
{
    internal sealed class BoundedResponseBuffer
    {
        private static readonly Encoding StrictUtf8 =
            new UTF8Encoding(
                encoderShouldEmitUTF8Identifier: false,
                throwOnInvalidBytes: true
            );

        private readonly byte[] _bytes;
        private int _count;
        private ulong? _declaredLength;

        public BoundedResponseBuffer(int maximumBytes)
        {
            if (maximumBytes <= 0)
            {
                throw new ArgumentOutOfRangeException(
                    nameof(maximumBytes)
                );
            }

            _bytes = new byte[maximumBytes];
        }

        public bool IsRejected { get; private set; }

        public bool TrySetDeclaredLength(ulong declaredLength)
        {
            if (
                IsRejected
                || declaredLength > (ulong)_bytes.Length
                || declaredLength < (ulong)_count
            )
            {
                IsRejected = true;
                return false;
            }

            _declaredLength = declaredLength;
            return true;
        }

        public bool TryAppend(byte[] data, int dataLength)
        {
            if (
                IsRejected
                || data == null
                || dataLength < 0
                || dataLength > data.Length
                || dataLength > _bytes.Length - _count
                || (
                    _declaredLength.HasValue
                    && (ulong)(_count + dataLength)
                        > _declaredLength.Value
                )
            )
            {
                IsRejected = true;
                return false;
            }

            if (dataLength > 0)
            {
                Buffer.BlockCopy(
                    data,
                    0,
                    _bytes,
                    _count,
                    dataLength
                );
                _count += dataLength;
            }

            return true;
        }

        public bool TryGetUtf8(out string responseText)
        {
            responseText = string.Empty;
            if (IsRejected)
            {
                return false;
            }

            try
            {
                responseText = StrictUtf8.GetString(
                    _bytes,
                    0,
                    _count
                );
                return true;
            }
            catch (DecoderFallbackException)
            {
                IsRejected = true;
                return false;
            }
        }
    }
}
