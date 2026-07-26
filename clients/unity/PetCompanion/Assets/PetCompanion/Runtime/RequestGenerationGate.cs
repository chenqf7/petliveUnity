namespace PetCompanion.Runtime
{
    internal sealed class RequestGenerationGate
    {
        private ulong _current;

        public ulong Begin()
        {
            Advance();
            return _current;
        }

        public void Invalidate()
        {
            Advance();
        }

        public bool IsCurrent(ulong generation)
        {
            return generation != 0 && generation == _current;
        }

        private void Advance()
        {
            unchecked
            {
                _current++;
            }

            if (_current == 0)
            {
                _current = 1;
            }
        }
    }
}
