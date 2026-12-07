#include <memory>

int main()
{
    int* borrowed = nullptr;
    {
        auto owner = std::make_unique<int>(42);
        borrowed = owner.get();
        int value = *borrowed;
    }
    return 0;
}
