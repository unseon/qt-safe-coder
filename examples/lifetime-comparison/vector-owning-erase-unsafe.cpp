#include <memory>
#include <vector>

int main()
{
    std::vector<std::unique_ptr<int>> owners;
    owners.push_back(std::make_unique<int>(1));
    owners.push_back(std::make_unique<int>(2));
    int* borrowed = owners[0].get();
    owners.erase(owners.begin());
    return *borrowed;
}
