using UnityEngine.Networking;

namespace PetCompanion.Runtime
{
    internal sealed class BoundedDownloadHandler
        : DownloadHandlerScript
    {
        private const int TransferBufferBytes = 4096;

        private readonly BoundedResponseBuffer _response =
            new BoundedResponseBuffer(
                BackendProtocol.MaximumResponseBytes
            );

        public BoundedDownloadHandler()
            : base(new byte[TransferBufferBytes])
        {
        }

        public bool TryGetUtf8(out string responseText)
        {
            return _response.TryGetUtf8(out responseText);
        }

        protected override byte[] GetData()
        {
            return null;
        }

        protected override bool ReceiveData(
            byte[] data,
            int dataLength
        )
        {
            return _response.TryAppend(data, dataLength);
        }

        protected override void ReceiveContentLengthHeader(
            ulong contentLength
        )
        {
            _response.TrySetDeclaredLength(contentLength);
        }
    }
}
